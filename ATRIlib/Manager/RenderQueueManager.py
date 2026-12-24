import asyncio
import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Optional

from pymongo.errors import DuplicateKeyError

from ATRIlib.Config import config as app_config
from ATRIlib.DB.Mongodb import (
    BEIJING_TZ,
    beijing_today_str,
    db_bind,
    db_bp,
    db_cn1000,
    db_render_done,
    db_render_daily_issues,
    db_render_pending,
    db_render_rendering,
    db_render_skip,
    db_render_watermark,
    db_score,
    db_user,
    format_api_utc,
    parse_api_utc,
    utc_now,
    utc_now_iso,
)

logger = logging.getLogger(__name__)
_registered_wake_urls: set[str] = set()

_ALLOWED_WATERMARK_KEYS = (
    "_id",
    "watermark_date",
    "cn1000_pp",
    "cn1000_user_id",
    "max_rendering",
    "lease_seconds",
    "max_attempts",
    "updated_at",
)


def _validate_date_str(value: str) -> str:
    text = str(value).strip()
    datetime.strptime(text, "%Y-%m-%d")
    return text


def _default_watermark() -> dict:
    return {
        "_id": "global",
        "watermark_date": beijing_today_str(),
        "cn1000_pp": 0.0,
        "max_rendering": 4,
        "lease_seconds": 1800,
        "max_attempts": 3,
        "updated_at": utc_now_iso(),
    }


MUTABLE_WATERMARK_FIELDS = {
    "watermark_date": _validate_date_str,
    "max_rendering": int,
    "lease_seconds": int,
    "max_attempts": int,
}


def _parse_iso_to_bj(value) -> Optional[datetime]:
    """仅在内存比较或展示时，将库内/API 的 UTC 时间转换为 UTC+8。"""
    dt_utc = parse_api_utc(value)
    return dt_utc.astimezone(BEIJING_TZ) if dt_utc is not None else None


_MOD_ORDER = ("EZ", "NF", "HD", "NC", "DT", "HT", "HR", "FL", "PF", "SD", "SO", "SV2", "TD")
_MOD_RANK = {m: i for i, m in enumerate(_MOD_ORDER)}


def _normalize_mods(mods) -> list[str]:
    """大写去重、剔除 CL 标记，并按常规阅读顺序排序（如 HD 在 DT/NC 前）。"""
    result = []
    seen = set()
    for idx, m in enumerate(mods or []):
        acronym = ""
        if isinstance(m, str):
            acronym = m.strip().upper()
        elif isinstance(m, dict) and m.get("acronym"):
            acronym = str(m["acronym"]).strip().upper()
        if not acronym or acronym == "CL" or acronym in seen:
            continue
        seen.add(acronym)
        result.append((acronym, idx))
    result.sort(key=lambda pair: (_MOD_RANK.get(pair[0], len(_MOD_ORDER)), pair[1]))
    return [m for m, _ in result]


def get_watermark() -> dict:
    defaults = _default_watermark()
    doc = db_render_watermark.collection.find_one({"_id": "global"})
    if not doc:
        db_render_watermark.collection.update_one(
            {"_id": "global"},
            {"$setOnInsert": {k: v for k, v in defaults.items() if k != "_id"}},
            upsert=True,
        )
        return defaults
    merged = dict(defaults)
    for key in _ALLOWED_WATERMARK_KEYS:
        if key in doc and doc[key] is not None:
            merged[key] = doc[key]
    return merged


def update_watermark(patch: dict) -> dict:
    updates = {}
    for key, caster in MUTABLE_WATERMARK_FIELDS.items():
        if key in patch and patch[key] is not None:
            updates[key] = caster(patch[key])
    updates["updated_at"] = utc_now_iso()
    defaults = _default_watermark()
    db_render_watermark.collection.update_one(
        {"_id": "global"},
        {
            "$set": updates,
            "$setOnInsert": {k: v for k, v in defaults.items() if k not in updates and k != "_id"},
        },
        upsert=True,
    )
    return get_watermark()


def advance_watermark_date(target_date: Optional[str] = None) -> dict:
    """将日期水位线单调推进到 target_date（默认为昨天北京日期，保留 1 天重叠窗口兜底超时或提前跳过）。"""
    if target_date is None:
        target_date = (utc_now().astimezone(BEIJING_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        target_date = _validate_date_str(target_date)
    wm = get_watermark()
    current = str(wm.get("watermark_date") or "")
    if not current or current < target_date:
        return update_watermark({"watermark_date": target_date})
    return wm


def register_wake_url(wake_url: Optional[str]):
    if not wake_url:
        return
    text = str(wake_url).strip()
    if text.startswith(("http://", "https://")):
        _registered_wake_urls.add(text)


def _send_wake_sync(urls: list[str], score_id: Optional[int], token: str):
    import requests

    headers = {"X-Render-Token": token} if token else {}
    payload = {"score_id": int(score_id) if score_id is not None else None}
    for url in urls:
        try:
            requests.post(url, json=payload, headers=headers, timeout=3)
        except Exception as exc:
            logger.debug("Wake push failed for %s: %s", url, exc)


def notify_studios_wake(score_id: Optional[int] = None):
    """非阻塞主动唤醒所有已配置或已注册的 atri-bili-studio 实例。"""
    urls = sorted({*getattr(app_config, "studio_wake_urls", []), *_registered_wake_urls})
    if not urls:
        return
    token = getattr(app_config, "render_api_token", "") or ""
    t = threading.Thread(
        target=_send_wake_sync,
        args=(urls, score_id, token),
        daemon=True,
    )
    t.start()


def check_user_eligibility(user_id: int, user_total_pp: Optional[float] = None) -> dict:
    """
    入队资格校验：
    - CN#1000 在榜玩家直接具备资格；
    - 非 CN#1000 玩家必须同时满足 bind.verify == True 且 玩家总 PP > CN#1000 门槛 (cn1000_pp)。
    """
    uid = int(user_id)
    in_cn1000 = db_cn1000.find_one({"user_id": uid, "active": True}) is not None
    is_verified = db_bind.find_one({"user_id": uid, "verify": True}) is not None
    if in_cn1000:
        return {
            "eligible": True,
            "pool_source": "cn1000+verified" if is_verified else "cn1000",
            "is_verified": is_verified,
            "reason": "ok",
        }
    if not is_verified:
        return {
            "eligible": False,
            "pool_source": "",
            "is_verified": False,
            "reason": "need_verify",
        }
    raw_cn1000_pp = get_watermark().get("cn1000_pp")
    cn1000_pp = float(raw_cn1000_pp) if raw_cn1000_pp is not None else 0.0
    if raw_cn1000_pp is None or cn1000_pp <= 0:
        return {
            "eligible": False,
            "pool_source": "",
            "is_verified": True,
            "reason": "cn1000_pp_empty",
            "cn1000_pp": None,
        }
    if user_total_pp is None:
        user_doc = db_user.find_one({"id": uid}) or {}
        user_total_pp = float((user_doc.get("statistics") or {}).get("pp") or 0.0)
    total_pp = float(user_total_pp or 0.0)
    if total_pp <= cn1000_pp:
        return {
            "eligible": False,
            "pool_source": "",
            "is_verified": True,
            "reason": "below_cn1000_total_pp",
            "user_total_pp": total_pp,
            "cn1000_pp": cn1000_pp,
        }
    return {
        "eligible": True,
        "pool_source": "verified",
        "is_verified": True,
        "reason": "ok",
        "user_total_pp": total_pp,
        "cn1000_pp": cn1000_pp,
    }


def is_user_eligible_for_render_pool(user_id: int) -> tuple[bool, str, bool]:
    res = check_user_eligibility(user_id)
    return res["eligible"], res["pool_source"], res["is_verified"]


def is_score_at_or_after_watermark(ended_at_str: str, watermark_date: str) -> bool:
    ended_bj = _parse_iso_to_bj(ended_at_str)
    if ended_bj is None or not watermark_date:
        return False
    ended_date = ended_bj.strftime("%Y-%m-%d")
    return ended_date >= watermark_date


def score_exists_anywhere(score_id: int) -> Optional[str]:
    sid = int(score_id)
    for name, coll in (
        ("render_done", db_render_done),
        ("render_rendering", db_render_rendering),
        ("render_pending", db_render_pending),
        ("render_skip", db_render_skip),
    ):
        if coll.collection.find_one({"_id": sid}, {"_id": 1}) is not None:
            return name
    return None


def build_render_task_doc(bp1: dict, pool_source: str, is_verified: bool) -> dict:
    now_iso = utc_now_iso()
    user = bp1.get("user") or {}
    beatmap = bp1.get("beatmap") or {}
    beatmapset = bp1.get("beatmapset") or {}
    stats = bp1.get("statistics") or {}
    covers = beatmapset.get("covers") or {}

    score_id = int(bp1["id"])
    user_id = int(user.get("id") or bp1.get("user_id") or 0)
    beatmap_id = int(beatmap.get("id") or bp1.get("beatmap_id") or 0)
    beatmapset_id = int(beatmapset.get("id") or beatmap.get("beatmapset_id") or 0)

    raw_acc = float(bp1.get("accuracy") or 0.0)
    acc_pct = raw_acc * 100.0 if raw_acc <= 1.0 else raw_acc

    ended_at = bp1.get("ended_at") or bp1.get("created_at") or ""

    client_mode = "LAZER" if (bp1.get("build_id") or not bp1.get("legacy_score_id")) else "STABLE"

    count_300 = int(stats.get("great", stats.get("count_300", 0)) or 0)
    count_100 = int(stats.get("ok", stats.get("count_100", 0)) or 0)
    count_50 = int(stats.get("meh", stats.get("count_50", 0)) or 0)
    misses = int(stats.get("miss", stats.get("count_miss", 0)) or 0)
    slider_breaks = int(stats.get("slider_break", stats.get("slider_breaks", 0)) or 0)

    cover_url = (
        covers.get("cover@2x")
        or covers.get("cover")
        or (
            f"https://assets.ppy.sh/beatmaps/{beatmapset_id}/covers/cover@2x.jpg"
            if beatmapset_id
            else ""
        )
    )
    avatar_url = user.get("avatar_url") or (f"https://a.ppy.sh/{user_id}" if user_id else "")

    return {
        "_id": score_id,
        "score_id": score_id,
        "user_id": user_id,
        "username": user.get("username") or "",
        "avatar_url": avatar_url,
        "country_code": user.get("country_code") or "CN",
        "pool_source": pool_source,
        "is_verified": bool(is_verified),
        "priority": 2 if is_verified else 1,
        "beatmap_id": beatmap_id,
        "beatmapset_id": beatmapset_id,
        "checksum": beatmap.get("checksum") or "",
        "title": beatmapset.get("title") or "",
        "title_unicode": beatmapset.get("title_unicode") or beatmapset.get("title") or "",
        "artist": beatmapset.get("artist") or "",
        "artist_unicode": beatmapset.get("artist_unicode") or beatmapset.get("artist") or "",
        "version": beatmap.get("version") or "",
        "creator": beatmapset.get("creator") or "",
        "status": beatmap.get("status") or beatmapset.get("status") or "",
        "cover_url": cover_url,
        "stars": float(beatmap.get("difficulty_rating") or 0.0),
        "cs": float(beatmap.get("cs") or 0.0),
        "ar": float(beatmap.get("ar") or 0.0),
        "od": float(beatmap.get("accuracy") or beatmap.get("od") or 0.0),
        "hp": float(beatmap.get("drain") or beatmap.get("hp") or 0.0),
        "bpm": float(beatmap.get("bpm") or beatmapset.get("bpm") or 0.0),
        "length_sec": int(beatmap.get("total_length") or 0),
        "map_max_combo": int(beatmap.get("max_combo") or 0),
        "pp": float(bp1.get("pp") or 0.0),
        "accuracy": round(acc_pct, 4),
        "max_combo": int(bp1.get("max_combo") or 0),
        "rank": bp1.get("rank") or "",
        "mods": _normalize_mods(bp1.get("mods")),
        "statistics": {
            "count_300": count_300,
            "count_100": count_100,
            "count_50": count_50,
            "misses": misses,
            "slider_breaks": slider_breaks,
        },
        "client_mode": client_mode,
        "has_replay": bool(bp1.get("has_replay", bp1.get("replay", False))),
        "ended_at": ended_at,
        "attempts": 0,
        "created_at": now_iso,
        "updated_at": now_iso,
    }


def check_and_enqueue_bp1(
    bp1: dict,
    now_bj: Optional[datetime] = None,
    user_total_pp: Optional[float] = None,
) -> dict:
    """检查玩家 BP1 日期是否 >= watermark_date，按 has_replay 写入 render_pending 或 render_skip。"""
    if not bp1 or "id" not in bp1:
        return {"action": "ignored", "reason": "invalid_bp1"}

    user = bp1.get("user") or {}
    user_id = int(user.get("id") or bp1.get("user_id") or 0)
    score_id = int(bp1["id"])
    if not user_id:
        return {"action": "ignored", "reason": "missing_user_id"}

    if user_total_pp is None:
        raw_stats = user.get("statistics") or {}
        if raw_stats.get("pp") is not None:
            user_total_pp = float(raw_stats["pp"])

    elig = check_user_eligibility(user_id, user_total_pp=user_total_pp)
    if not elig["eligible"]:
        action = "failed" if elig["reason"] == "cn1000_pp_empty" else "ignored"
        return {
            "action": action,
            "reason": elig["reason"],
            "score_id": score_id,
            **{k: v for k, v in elig.items() if k in ("user_total_pp", "cn1000_pp")},
        }
    pool_source = elig["pool_source"]
    is_verified = elig["is_verified"]

    wm = get_watermark()
    watermark_date = str(wm.get("watermark_date") or "")
    ended_at = bp1.get("ended_at") or bp1.get("created_at") or ""
    if not is_score_at_or_after_watermark(ended_at, watermark_date):
        return {"action": "ignored", "reason": "below_watermark_date", "score_id": score_id}

    existing_table = score_exists_anywhere(score_id)
    if existing_table is not None:
        return {
            "action": "ignored",
            "reason": f"duplicate:{existing_table}",
            "score_id": score_id,
        }

    task_doc = build_render_task_doc(bp1, pool_source, is_verified)
    now_iso = utc_now_iso()

    if not task_doc["has_replay"]:
        skip_doc = {
            **task_doc,
            "skip_reason": "no_replay",
            "error_detail": "score has_replay=false",
            "updated_at": now_iso,
        }
        try:
            db_render_skip.collection.insert_one(skip_doc)
        except DuplicateKeyError:
            return {"action": "ignored", "reason": "duplicate:render_skip", "score_id": score_id}
        return {"action": "skipped", "reason": "no_replay", "score_id": score_id}

    try:
        db_render_pending.collection.insert_one(task_doc)
    except DuplicateKeyError:
        return {"action": "ignored", "reason": "duplicate:render_pending", "score_id": score_id}

    notify_studios_wake(score_id)
    return {"action": "enqueued", "score_id": score_id, "pool_source": pool_source}


def claim_render_task(worker_id: str) -> tuple[Optional[dict], str]:
    """原子领取渲染任务：render_pending -> render_rendering。"""
    wm = get_watermark()
    max_rendering = int(wm.get("max_rendering", 4))
    current_rendering = db_render_rendering.collection.count_documents({})
    if current_rendering >= max_rendering:
        return None, "max_rendering_reached"

    doc = db_render_pending.collection.find_one_and_delete(
        {},
        sort=[("priority", -1), ("pp", -1), ("created_at", 1)],
    )
    if not doc:
        return None, "empty"

    now = utc_now()
    now_iso = format_api_utc(now)
    lease_seconds = int(wm.get("lease_seconds", 1800))
    lease_until = format_api_utc(now + timedelta(seconds=lease_seconds))
    rendering_doc = {
        **doc,
        "worker_id": worker_id,
        "lease_until": lease_until,
        "attempts": int(doc.get("attempts", 0)) + 1,
        "updated_at": now_iso,
    }
    try:
        db_render_rendering.collection.insert_one(rendering_doc)
    except Exception:
        # 回滚到 pending 避免丢任务
        try:
            db_render_pending.collection.insert_one(doc)
        except Exception:
            pass
        raise

    return rendering_doc, "claimed"


def heartbeat_render_task(
    score_id: int, worker_id: str, progress: Optional[str] = None
) -> Optional[dict]:
    sid = int(score_id)
    wm = get_watermark()
    now = utc_now()
    lease_until = format_api_utc(now + timedelta(seconds=int(wm.get("lease_seconds", 1800))))
    updates = {
        "lease_until": lease_until,
        "updated_at": format_api_utc(now),
    }
    if progress is not None:
        updates["progress"] = progress

    res = db_render_rendering.collection.update_one(
        {"_id": sid, "worker_id": worker_id},
        {"$set": updates},
    )
    if getattr(res, "matched_count", 0) == 0:
        return None
    return db_render_rendering.collection.find_one({"_id": sid})


def complete_render_task(score_id: int, payload: Optional[dict] = None) -> Optional[dict]:
    """原子完成渲染任务：render_rendering -> render_done。"""
    sid = int(score_id)
    payload = payload or {}
    doc = db_render_rendering.collection.find_one_and_delete({"_id": sid})
    if not doc:
        existing = db_render_done.collection.find_one({"_id": sid})
        return existing

    now_iso = utc_now_iso()
    done_doc = {
        **doc,
        "updated_at": now_iso,
        "bvid": payload.get("bvid"),
        "aid": payload.get("aid"),
        "video_url": payload.get("video_url"),
        "upload_status": payload.get("upload_status") or "done",
        "worker_id": payload.get("worker_id") or doc.get("worker_id"),
        "render_duration_sec": payload.get("render_duration_sec"),
        "extra": payload.get("extra"),
    }
    done_doc.pop("lease_until", None)
    try:
        db_render_done.collection.insert_one(done_doc)
    except DuplicateKeyError:
        return db_render_done.collection.find_one({"_id": sid})
    return done_doc


def skip_render_task(
    score_id: int,
    skip_reason: str,
    error_detail: str = "",
    worker_id: Optional[str] = None,
) -> Optional[dict]:
    """原子跳过渲染任务：render_rendering/render_pending -> render_skip。"""
    sid = int(score_id)
    doc = db_render_rendering.collection.find_one_and_delete({"_id": sid})
    if not doc:
        doc = db_render_pending.collection.find_one_and_delete({"_id": sid})
    if not doc:
        existing = db_render_skip.collection.find_one({"_id": sid})
        return existing

    now_iso = utc_now_iso()
    skip_doc = {
        **doc,
        "skip_reason": skip_reason,
        "error_detail": error_detail,
        "worker_id": worker_id or doc.get("worker_id"),
        "updated_at": now_iso,
    }
    skip_doc.pop("lease_until", None)
    try:
        db_render_skip.collection.insert_one(skip_doc)
    except DuplicateKeyError:
        return db_render_skip.collection.find_one({"_id": sid})
    return skip_doc


def reclaim_expired_render_tasks() -> dict:
    """回收租约超时的 render_rendering 任务（按 UTC 时间戳比较，兼容旧时区格式）。"""
    wm = get_watermark()
    max_attempts = int(wm.get("max_attempts", 3))
    now_utc = utc_now()
    now_iso = format_api_utc(now_utc)

    active_docs = list(db_render_rendering.collection.find({}))
    expired = []
    for item in active_docs:
        lease_dt = parse_api_utc(item.get("lease_until"))
        if lease_dt is not None and lease_dt < now_utc:
            expired.append(item)

    requeued = 0
    skipped = 0
    for item in expired:
        doc = db_render_rendering.collection.find_one_and_delete(
            {"_id": item["_id"], "lease_until": item.get("lease_until")}
        )
        if not doc:
            continue
        attempts = int(doc.get("attempts", 0))
        if attempts >= max_attempts:
            skip_doc = {
                **doc,
                "skip_reason": "lease_expired_max_retries",
                "error_detail": f"exceeded max_attempts={max_attempts}",
                "updated_at": now_iso,
            }
            skip_doc.pop("lease_until", None)
            try:
                db_render_skip.collection.insert_one(skip_doc)
            except DuplicateKeyError:
                pass
            skipped += 1
        else:
            retry_doc = {**doc, "updated_at": now_iso}
            for k in ("worker_id", "lease_until", "progress"):
                retry_doc.pop(k, None)
            try:
                db_render_pending.collection.insert_one(retry_doc)
            except DuplicateKeyError:
                pass
            requeued += 1

    return {"checked": len(expired), "requeued": requeued, "skipped": skipped}


def requeue_task(score_id: int) -> Optional[dict]:
    """将 render_skip 中的任务重置并移回 render_pending。"""
    sid = int(score_id)
    doc = db_render_skip.collection.find_one_and_delete({"_id": sid})
    if not doc:
        return None
    now_iso = utc_now_iso()
    pending_doc = {**doc, "attempts": 0, "updated_at": now_iso}
    for k in ("skip_reason", "error_detail", "worker_id", "lease_until"):
        pending_doc.pop(k, None)
    try:
        db_render_pending.collection.insert_one(pending_doc)
    except DuplicateKeyError:
        return db_render_pending.collection.find_one({"_id": sid})
    notify_studios_wake(sid)
    return pending_doc


async def manual_check_user_bp1(
    qq_id: int,
    osuname: Optional[str] = None,
    fetch_bps_fn: Optional[Callable[[int], Awaitable[list]]] = None,
    fetch_user_fn: Optional[Callable[[int], Awaitable[dict]]] = None,
    fetch_user_by_name_fn: Optional[Callable[[str], Awaitable[dict]]] = None,
) -> dict:
    """
    手动触发检查 BP1（支持自己或指定其他玩家）：
    - 不传 osuname 时默认检查自己，未绑定时提示 `!getbind`；
    - 传入 osuname 时检查目标玩家，非 CN#1000 且未绑定/未认证时仅提示对应指令，不直接触发 OAuth 链接；
    - 非 CN#1000 必须已通过 osu! 官方认证 (bind.verify == True)，且玩家总 PP > CN#1000 总 PP 门槛；
    - 立即拉取最新用户信息与 BP100，符合日期水位线则直接入队并主动唤醒渲染端。
    """
    from ATRIlib.Manager.UserManager import update_bp, update_user

    target_name_arg = (osuname or "").strip()
    is_other = bool(target_name_arg)
    target_label = target_name_arg
    prefetched_userdata: Optional[dict] = None

    if not is_other:
        bind = db_bind.find_one({"id": int(qq_id)})
        if not bind or not bind.get("user_id"):
            return {
                "ok": False,
                "status": "not_bound",
                "message": "未找到绑定记录，请先发送 !getbind <osu用户名> 绑定 osu! 账号，再使用 !cbp。",
            }

        user_id = int(bind["user_id"])
        in_cn1000 = db_cn1000.find_one({"user_id": user_id, "active": True}) is not None
        is_verified = bool(bind.get("verify"))

        if not in_cn1000 and not is_verified:
            return {
                "ok": False,
                "status": "need_verify",
                "message": (
                    "你当前不在 CN#1000 且未完成 osu! 官方认证。\n"
                    "请先发送 !verify 完成官方认证后再使用 !cbp。"
                ),
            }
    else:
        user_id = 0
        if target_name_arg.isdigit():
            uid = int(target_name_arg)
            cn_doc = db_cn1000.find_one({"user_id": uid, "active": True})
            u_doc = db_user.find_one({"id": uid})
            if cn_doc:
                user_id = uid
                target_label = cn_doc.get("username") or str(uid)
            elif u_doc:
                user_id = uid
                target_label = u_doc.get("username") or str(uid)
            else:
                if fetch_user_fn is None:
                    from ATRIlib.API.PPYapiv2 import UserNotFound, get_user_info_fromid

                    fetch_user_fn = get_user_info_fromid
                else:
                    UserNotFound = Exception
                try:
                    fetched = await fetch_user_fn(uid)
                except UserNotFound:
                    fetched = None
                if not isinstance(fetched, dict) or not fetched.get("id"):
                    return {
                        "ok": False,
                        "status": "user_not_found",
                        "message": f"未找到玩家 {target_name_arg}。",
                    }
                prefetched_userdata = fetched
                user_id = int(fetched["id"])
                target_label = fetched.get("username") or str(user_id)
        else:
            name_query = {"username": {"$regex": f"^{re.escape(target_name_arg)}$", "$options": "i"}}
            cn_doc = db_cn1000.collection.find_one({**name_query, "active": True})
            u_doc = db_user.collection.find_one(name_query) if not cn_doc else None
            if cn_doc and cn_doc.get("user_id"):
                user_id = int(cn_doc["user_id"])
                target_label = cn_doc.get("username") or target_name_arg
            elif u_doc and u_doc.get("id"):
                user_id = int(u_doc["id"])
                target_label = u_doc.get("username") or target_name_arg
            else:
                if fetch_user_by_name_fn is None:
                    from ATRIlib.API.PPYapiv2 import UserNotFound, get_user_info

                    fetch_user_by_name_fn = get_user_info
                else:
                    UserNotFound = Exception
                try:
                    fetched = await fetch_user_by_name_fn(target_name_arg)
                except UserNotFound:
                    fetched = None
                if not isinstance(fetched, dict) or not fetched.get("id"):
                    return {
                        "ok": False,
                        "status": "user_not_found",
                        "message": f"未找到玩家 {target_name_arg}。",
                    }
                prefetched_userdata = fetched
                user_id = int(fetched["id"])
                target_label = fetched.get("username") or target_name_arg

        in_cn1000 = db_cn1000.find_one({"user_id": user_id, "active": True}) is not None
        if not in_cn1000:
            target_bind = db_bind.find_one({"user_id": user_id})
            is_verified = db_bind.find_one({"user_id": user_id, "verify": True}) is not None
            if target_bind is None:
                return {
                    "ok": False,
                    "status": "target_not_bound",
                    "message": (
                        f"玩家 {target_label} 不在 CN#1000 且尚未绑定账号。\n"
                        f"请先由该玩家发送 !getbind {target_label} 绑定并发送 !verify 完成官方认证后再使用 !cbp。"
                    ),
                }
            if not is_verified:
                return {
                    "ok": False,
                    "status": "need_verify",
                    "message": (
                        f"玩家 {target_label} 不在 CN#1000 且尚未完成 osu! 官方认证。\n"
                        "请先由该玩家发送 !verify 完成官方认证后再使用 !cbp。"
                    ),
                }

    user_total_pp: Optional[float] = None
    if not in_cn1000:
        if prefetched_userdata is not None:
            userdata = prefetched_userdata
        else:
            if fetch_user_fn is None:
                from ATRIlib.API.PPYapiv2 import get_user_info_fromid

                fetch_user_fn = get_user_info_fromid
            userdata = await fetch_user_fn(user_id)
        if isinstance(userdata, dict) and userdata.get("id"):
            update_user(userdata)
            user_total_pp = float((userdata.get("statistics") or {}).get("pp") or 0.0)
            if userdata.get("username"):
                target_label = userdata["username"]

        elig = check_user_eligibility(user_id, user_total_pp=user_total_pp)
        if not elig["eligible"]:
            if elig["reason"] == "cn1000_pp_empty":
                return {
                    "ok": False,
                    "status": "cn1000_pp_empty",
                    "message": "上传检查失败：CN 第 1000 名 PP 为空，无法校验门槛。",
                }
            if elig["reason"] == "below_cn1000_total_pp":
                subject = f"玩家 {target_label} 的总 PP" if is_other else "你的总 PP"
                return {
                    "ok": False,
                    "status": "below_cn1000_total_pp",
                    "user_total_pp": elig["user_total_pp"],
                    "cn1000_pp": elig["cn1000_pp"],
                    "message": (
                        f"未满足上传要求：非 CN#1000 玩家总 PP 必须高于 CN#1000 门槛\n"
                        f"{subject}: {elig['user_total_pp']:.2f}pp <= CN#1000: {elig['cn1000_pp']:.2f}pp"
                    ),
                }

    if fetch_bps_fn is None:
        from ATRIlib.API.PPYapiv2 import get_user_best_all_info

        fetch_bps_fn = get_user_best_all_info

    bpdatas = await fetch_bps_fn(user_id)
    if not bpdatas:
        no_bp_msg = f"未获取到玩家 {target_label} 的 BP 记录。" if is_other else "未获取到你的 BP 记录。"
        return {"ok": False, "status": "no_bp", "message": no_bp_msg}

    update_bp(bpdatas, run_bp1_hook=False)
    bp1 = bpdatas[0]
    res = check_and_enqueue_bp1(bp1, user_total_pp=user_total_pp)

    user = bp1.get("user") or {}
    beatmap = bp1.get("beatmap") or {}
    beatmapset = bp1.get("beatmapset") or {}
    mods = _normalize_mods(bp1.get("mods"))
    mods_str = f"+{''.join(mods)} " if mods else ""
    pp_val = float(bp1.get("pp") or 0.0)
    raw_acc = float(bp1.get("accuracy") or 0.0)
    acc_pct = raw_acc * 100.0 if raw_acc <= 1.0 else raw_acc
    ended_bj = _parse_iso_to_bj(bp1.get("ended_at") or bp1.get("created_at") or "")
    ended_bj_str = ended_bj.strftime("%Y-%m-%d %H:%M") if ended_bj else "未知"
    ended_date_bj = ended_bj.strftime("%Y-%m-%d") if ended_bj else "未知"
    summary = (
        f"{user.get('username') or uid_label(user_id)} - "
        f"{beatmapset.get('title') or ''} [{beatmap.get('version') or ''}] "
        f"{mods_str}{pp_val:.2f}pp ({acc_pct:.2f}%)\n达成时间(UTC+8): {ended_bj_str}"
    )

    owner_prefix = "该玩家" if is_other else "你"
    action = res.get("action")
    reason = res.get("reason") or ""
    if action == "enqueued":
        return {
            "ok": True,
            "status": "enqueued",
            "result": res,
            "message": f"BP1 检查通过，已加入渲染队列并唤醒上传端：\n{summary}",
        }
    if action == "skipped" and reason == "no_replay":
        return {
            "ok": True,
            "status": "no_replay",
            "result": res,
            "message": f"已更新 BP，但{owner_prefix}的 BP1 没有可下载的 replay，无法渲染：\n{summary}",
        }
    if reason == "below_watermark_date":
        wm_date = get_watermark().get("watermark_date") or ""
        return {
            "ok": True,
            "status": "below_watermark_date",
            "result": res,
            "message": (
                f"已更新 BP，但 BP1 日期 ({ended_date_bj}) 早于当前水位线 ({wm_date})，暂不入队：\n{summary}"
            ),
        }
    if reason.startswith("duplicate:"):
        where = reason.split(":", 1)[1]
        sid = int(bp1["id"])
        if where == "render_done":
            done_doc = db_render_done.collection.find_one({"_id": sid}) or {}
            link = done_doc.get("video_url") or (
                f"https://www.bilibili.com/video/{done_doc['bvid']}" if done_doc.get("bvid") else ""
            )
            extra = f"\n视频链接: {link}" if link else ""
            return {"ok": True, "status": "already_done", "result": res, "message": f"该 BP1 已完成上传：{extra}\n{summary}"}
        if where == "render_rendering":
            return {"ok": True, "status": "rendering", "result": res, "message": f"该 BP1 正在渲染/上传中：\n{summary}"}
        if where == "render_pending":
            return {"ok": True, "status": "pending", "result": res, "message": f"该 BP1 已在等待渲染队列中：\n{summary}"}
        if where == "render_skip":
            skip_doc = db_render_skip.collection.find_one({"_id": sid}) or {}
            return {
                "ok": True,
                "status": "already_skipped",
                "result": res,
                "message": f"该 BP1 之前已跳过 ({skip_doc.get('skip_reason') or 'unknown'})：\n{summary}",
            }
    return {"ok": False, "status": reason or action, "result": res, "message": f"BP1 未入队 ({reason or action})：\n{summary}"}


def uid_label(user_id: int) -> str:
    return f"uid:{user_id}"


def _serialize_doc(doc: dict) -> dict:
    out = {}
    for k, v in doc.items():
        if k == "_id":
            out["id"] = v
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


async def lookup_score_for_render(score_id: int) -> tuple[Optional[dict], str]:
    """
    按优先级查找渲染所需成绩元数据：
    1. render_pending / render_rendering / render_done / render_skip（零外部 API 调用）
    2. db_score（补齐 user 与 beatmap 元数据）
    3. osu! API v2 /scores/{score_id}
    """
    sid = int(score_id)
    for name, coll in (
        ("render_pending", db_render_pending),
        ("render_rendering", db_render_rendering),
        ("render_done", db_render_done),
        ("render_skip", db_render_skip),
    ):
        found = coll.collection.find_one({"_id": sid})
        if found is not None:
            doc = _serialize_doc(found)
            return doc, f"db:{name}"

    from ATRIlib.API import PPYapiv2

    raw_db_score = db_score.collection.find_one(
        {"$or": [{"id": sid}, {"legacy_score_id": sid}]}
    )
    if raw_db_score is not None:
        raw_score = {k: v for k, v in raw_db_score.items() if k != "_id"}
        raw_score["id"] = int(raw_score.get("id") or sid)
        uid = int(raw_score.get("user_id") or 0)
        if not raw_score.get("user") and uid > 0:
            user_doc = db_user.collection.find_one({"id": uid}) or {}
            cn_doc = db_cn1000.collection.find_one({"_id": uid}) or {}
            username = user_doc.get("username") or cn_doc.get("username") or ""
            avatar_url = user_doc.get("avatar_url") or cn_doc.get("avatar_url") or ""
            country_code = user_doc.get("country_code") or "CN"
            if not username:
                try:
                    api_user = await PPYapiv2.get_user_info_fromid(uid)
                    if isinstance(api_user, dict):
                        username = api_user.get("username") or ""
                        avatar_url = api_user.get("avatar_url") or avatar_url
                        country_code = api_user.get("country_code") or country_code
                except Exception as exc:
                    logger.warning("lookup_score_for_render user fetch failed uid=%s: %s", uid, exc)
            raw_score["user"] = {
                "id": uid,
                "username": username,
                "avatar_url": avatar_url,
                "country_code": country_code,
            }
        bid = int(raw_score.get("beatmap_id") or 0)
        if bid > 0 and not (raw_score.get("beatmap") and raw_score.get("beatmapset")):
            try:
                bm = await PPYapiv2.get_beatmap_info(bid)
                if isinstance(bm, dict):
                    raw_score["beatmap"] = bm
                    raw_score["beatmapset"] = bm.get("beatmapset") or {}
            except Exception as exc:
                logger.warning("lookup_score_for_render beatmap fetch failed bid=%s: %s", bid, exc)
        doc = build_render_task_doc(raw_score, pool_source="manual", is_verified=False)
        doc.pop("_id", None)
        return doc, "db:score"

    try:
        raw_score = await PPYapiv2.get_score_by_id(sid)
    except PPYapiv2.ScoreNotFound:
        return None, "not_found"
    if not isinstance(raw_score, dict):
        return None, "not_found"

    raw_score = dict(raw_score)
    raw_score["id"] = int(raw_score.get("id") or sid)
    bid = int(raw_score.get("beatmap_id") or (raw_score.get("beatmap") or {}).get("id") or 0)
    if bid > 0 and (not raw_score.get("beatmap") or not raw_score.get("beatmapset")):
        try:
            bm = await PPYapiv2.get_beatmap_info(bid)
            if isinstance(bm, dict):
                raw_score["beatmap"] = raw_score.get("beatmap") or bm
                raw_score["beatmapset"] = raw_score.get("beatmapset") or bm.get("beatmapset") or {}
        except Exception as exc:
            logger.warning("lookup_score_for_render api beatmap fetch failed bid=%s: %s", bid, exc)
    uid = int(raw_score.get("user_id") or (raw_score.get("user") or {}).get("id") or 0)
    if uid > 0 and not raw_score.get("user"):
        try:
            api_user = await PPYapiv2.get_user_info_fromid(uid)
            if isinstance(api_user, dict):
                raw_score["user"] = api_user
        except Exception as exc:
            logger.warning("lookup_score_for_render api user fetch failed uid=%s: %s", uid, exc)

    doc = build_render_task_doc(raw_score, pool_source="manual", is_verified=False)
    doc.pop("_id", None)
    return doc, "osu_api"


async def rescan_cached_bp1_for_watermark(watermark_date: Optional[str] = None) -> dict:
    """
    回扫 MongoDB db_bp 中已缓存的 BP1（不重新拉取全量玩家列表），
    把日期 >= watermark_date 且符合资格、尚未入队的成绩补入 render_pending 或 render_skip。
    """
    wm = get_watermark()
    target_date = _validate_date_str(watermark_date or wm.get("watermark_date") or beijing_today_str())

    cn_docs = list(db_cn1000.collection.find({"active": True}, {"user_id": 1}))
    vb_docs = list(db_bind.collection.find({"verify": True}, {"user_id": 1}))
    candidate_ids = list(
        dict.fromkeys(
            [int(d["user_id"]) for d in cn_docs if d.get("user_id")]
            + [int(d["user_id"]) for d in vb_docs if d.get("user_id")]
        )
    )
    if not candidate_ids:
        return {
            "watermark_date": target_date,
            "checked_users": 0,
            "matched_bp1": 0,
            "enqueued": 0,
            "skipped_no_replay": 0,
            "duplicates": 0,
            "errors": 0,
        }

    checked_users = 0
    matched_bp1 = 0
    enqueued = 0
    skipped_no_replay = 0
    duplicates = 0
    errors = 0

    cursor = db_bp.collection.find(
        {"id": {"$in": candidate_ids}},
        {"id": 1, "bps": 1, "bps_createdate": 1},
    )
    from ATRIlib.API.rate_limiter import PRIORITY_LOW, priority_context

    with priority_context(PRIORITY_LOW):
        for bp_doc in cursor:
            checked_users += 1
            uid = int(bp_doc.get("id") or 0)
            bps = bp_doc.get("bps") or []
            dates = bp_doc.get("bps_createdate") or []
            if not uid or not bps or not dates:
                continue
            score_id = int(bps[0])
            ended_at = dates[0]
            if not is_score_at_or_after_watermark(ended_at, target_date):
                continue
            matched_bp1 += 1

            elig = check_user_eligibility(uid)
            if not elig.get("eligible"):
                continue

            if score_exists_anywhere(score_id) is not None:
                duplicates += 1
                continue

            try:
                task, _src = await lookup_score_for_render(score_id)
                if not task:
                    errors += 1
                    continue
                now_iso = utc_now_iso()
                task_doc = {
                    **task,
                    "_id": score_id,
                    "score_id": score_id,
                    "pool_source": elig["pool_source"],
                    "is_verified": bool(elig["is_verified"]),
                    "priority": 2 if elig["is_verified"] else 1,
                    "has_replay": bool(task.get("has_replay", False)),
                    "attempts": 0,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
                if not task_doc["has_replay"]:
                    skip_doc = {
                        **task_doc,
                        "skip_reason": "no_replay",
                        "error_detail": "score has_replay=false",
                    }
                    try:
                        db_render_skip.collection.insert_one(skip_doc)
                        skipped_no_replay += 1
                    except DuplicateKeyError:
                        duplicates += 1
                else:
                    try:
                        db_render_pending.collection.insert_one(task_doc)
                        enqueued += 1
                        notify_studios_wake(score_id)
                    except DuplicateKeyError:
                        duplicates += 1
            except Exception as exc:
                logger.warning("rescan_cached_bp1_for_watermark score=%s failed: %s", score_id, exc)
                errors += 1

    return {
        "watermark_date": target_date,
        "checked_users": checked_users,
        "matched_bp1": matched_bp1,
        "enqueued": enqueued,
        "skipped_no_replay": skipped_no_replay,
        "duplicates": duplicates,
        "errors": errors,
    }


def check_eligible_pool_update_status(cutoff_utc: datetime) -> dict:
    """校验合格池（CN#1000 + verify 且 pp > cn1000_pp）在 cutoff_utc 后是否全部更新到位。"""
    effective_cutoff = (parse_api_utc(cutoff_utc) or utc_now()).replace(microsecond=0)
    active_cn1000 = db_cn1000.collection.count_documents({"active": True})
    cn1000_pp = float(get_watermark().get("cn1000_pp") or 0.0)

    cn1000_docs = list(
        db_cn1000.collection.find(
            {"active": True},
            {"user_id": 1, "country_rank": 1},
        ).sort("country_rank", 1)
    )
    cn1000_ids = [int(d["user_id"]) for d in cn1000_docs if d.get("user_id")]
    cn1000_set = set(cn1000_ids)

    verified_ids = list(
        dict.fromkeys(
            int(d["user_id"])
            for d in db_bind.find({"verify": True})
            if d.get("user_id") and int(d["user_id"]) not in cn1000_set
        )
    )
    eligible_verified_ids = []
    if verified_ids and cn1000_pp > 0:
        for d in db_user.collection.find(
            {"id": {"$in": verified_ids}},
            {"id": 1, "statistics.pp": 1},
        ):
            uid = d.get("id")
            total_pp = float((d.get("statistics") or {}).get("pp") or 0.0)
            if uid and total_pp > cn1000_pp:
                eligible_verified_ids.append(int(uid))

    eligible_ids = list(dict.fromkeys([*cn1000_ids, *eligible_verified_ids]))
    updated_ids = set()
    if eligible_ids:
        for d in db_bp.collection.find(
            {"id": {"$in": eligible_ids}},
            {"id": 1, "updated_at": 1},
        ):
            upd_dt = parse_api_utc(d.get("updated_at"))
            if d.get("id") and upd_dt is not None and upd_dt >= effective_cutoff:
                updated_ids.add(int(d["id"]))
    missing_user_ids = [uid for uid in eligible_ids if uid not in updated_ids]

    reasons = []
    if active_cn1000 < 1000:
        reasons.append(f"cn1000_incomplete:{active_cn1000}")
    if cn1000_pp <= 0:
        reasons.append("cn1000_pp_empty")
    if missing_user_ids:
        reasons.append(f"missing_bp:{len(missing_user_ids)}")

    return {
        "all_updated": len(reasons) == 0,
        "cutoff_at": format_api_utc(effective_cutoff),
        "active_cn1000": active_cn1000,
        "eligible_total": len(eligible_ids),
        "missing_count": len(missing_user_ids),
        "missing_user_ids": missing_user_ids,
        "reasons": reasons,
    }


def verify_and_advance_watermark(
    cutoff_utc: datetime,
    force_advance_on_issue: bool = False,
    target_date: Optional[str] = None,
) -> dict:
    """
    先校验合格池是否已全部更新，再推进日期水位线：
    - 全部更新到位：推进水位线，并将当天未解决的问题记录标记为 resolved=True；
    - 有漏项且 force_advance_on_issue=False（04:02 主更新）：暂缓推进，等待 06:00 补漏；
    - 有漏项且 force_advance_on_issue=True（06:00 补漏）：记录当天问题到 render_daily_issues 后推进水位线，便于后续补录。
    """
    status = check_eligible_pool_update_status(cutoff_utc)
    wm_before = get_watermark()
    today_str = beijing_today_str()
    now_iso = utc_now_iso()

    if status["all_updated"]:
        wm_after = advance_watermark_date(target_date)
        existing = db_render_daily_issues.collection.find_one({"_id": today_str})
        if existing and not existing.get("resolved"):
            db_render_daily_issues.collection.update_one(
                {"_id": today_str},
                {"$set": {"resolved": True, "updated_at": now_iso}},
            )
        return {
            "advanced": True,
            "recorded_issue": False,
            "watermark": wm_after,
            "status": status,
        }

    if not force_advance_on_issue:
        return {
            "advanced": False,
            "recorded_issue": False,
            "watermark": wm_before,
            "status": status,
        }

    wm_after = advance_watermark_date(target_date)
    issue_doc = {
        "_id": today_str,
        "date": today_str,
        "cutoff_at": status["cutoff_at"],
        "watermark_before": str(wm_before.get("watermark_date") or ""),
        "watermark_after": str(wm_after.get("watermark_date") or ""),
        "active_cn1000": status["active_cn1000"],
        "eligible_total": status["eligible_total"],
        "missing_count": status["missing_count"],
        "missing_user_ids": status["missing_user_ids"][:200],
        "reasons": status["reasons"],
        "resolved": False,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    mutable = {k: v for k, v in issue_doc.items() if k not in ("_id", "created_at")}
    db_render_daily_issues.collection.update_one(
        {"_id": today_str},
        {
            "$set": mutable,
            "$setOnInsert": {"created_at": now_iso},
        },
        upsert=True,
    )
    return {
        "advanced": True,
        "recorded_issue": True,
        "issue": issue_doc,
        "watermark": wm_after,
        "status": status,
    }


def list_daily_issues(limit: int = 20, unresolved_only: bool = False) -> list[dict]:
    query = {"resolved": False} if unresolved_only else {}
    cursor = db_render_daily_issues.collection.find(query).sort("date", -1).limit(max(1, min(int(limit), 100)))
    return [_serialize_doc(d) for d in cursor]


def get_render_queue_status(limit: int = 20) -> dict:
    wm = get_watermark()
    pending_count = db_render_pending.collection.count_documents({})
    rendering_count = db_render_rendering.collection.count_documents({})
    done_count = db_render_done.collection.count_documents({})
    skip_count = db_render_skip.collection.count_documents({})
    cn1000_active = db_cn1000.collection.count_documents({"active": True})
    verified_bind = db_bind.collection.count_documents({"verify": True})
    unresolved_issues = db_render_daily_issues.collection.count_documents({"resolved": False})

    def _recent(coll, sort_field):
        cursor = coll.collection.find({}).sort(sort_field, -1).limit(limit)
        return [_serialize_doc(d) for d in cursor]

    return {
        "counts": {
            "pending": pending_count,
            "rendering": rendering_count,
            "done": done_count,
            "skip": skip_count,
            "cn1000_active": cn1000_active,
            "verified_bind": verified_bind,
            "unresolved_issues": unresolved_issues,
        },
        "watermark": _serialize_doc(wm),
        "daily_issues": list_daily_issues(limit=min(limit, 10)),
        "pending": _recent(db_render_pending, "created_at"),
        "rendering": _recent(db_render_rendering, "updated_at"),
        "done": _recent(db_render_done, "updated_at"),
        "skip": _recent(db_render_skip, "updated_at"),
    }
