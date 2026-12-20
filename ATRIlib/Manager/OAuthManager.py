import secrets
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Optional

from ATRIlib.Config import config
from ATRIlib.DB.Mongodb import (
    BEIJING_TZ,
    beijing_now,
    db_bind,
    db_oauth_state,
    update_db_bind,
)
from ATRIlib.Manager.UserManager import update_user

OAUTH_STATE_TTL_SECONDS = 600


def create_osu_oauth_login(
    qq_id: int,
    redirect_uri: Optional[str] = None,
    authorize_url_fn: Optional[Callable[..., str]] = None,
) -> dict:
    """生成 osu! OAuth2 登录链接并写入一次性 state。"""
    target_redirect = redirect_uri or config.osu_oauth_redirect_uri
    if not target_redirect:
        raise ValueError("OSU_OAUTH_REDIRECT_URI 未配置")

    if authorize_url_fn is None:
        from ATRIlib.API.PPYapiv2 import build_osu_oauth_authorize_url

        authorize_url_fn = build_osu_oauth_authorize_url

    bind = db_bind.find_one({"id": int(qq_id)})
    if not bind or not bind.get("user_id"):
        raise ValueError("未找到绑定记录，请先绑定 osu! 账号后再进行官方认证")
    expected_osu_id = int(bind["user_id"])

    now = beijing_now()
    expires_at = (now + timedelta(seconds=OAUTH_STATE_TTL_SECONDS)).isoformat()
    state = secrets.token_urlsafe(32)

    db_oauth_state.collection.delete_many({"qq_id": int(qq_id)})
    db_oauth_state.collection.insert_one(
        {
            "_id": state,
            "qq_id": int(qq_id),
            "expected_osu_id": expected_osu_id,
            "redirect_uri": target_redirect,
            "created_at": now.isoformat(),
            "expires_at": expires_at,
        }
    )

    auth_url = authorize_url_fn(
        state=state,
        client_id=config.osu_oauth_client_id,
        redirect_uri=target_redirect,
        scope="identify",
    )
    return {
        "state": state,
        "auth_url": auth_url,
        "expires_in": OAUTH_STATE_TTL_SECONDS,
    }


def _parse_iso_dt(value: str) -> datetime:
    text = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(BEIJING_TZ)


async def handle_osu_oauth_callback(
    code: str,
    state: str,
    exchange_fn: Optional[Callable[..., Awaitable[dict]]] = None,
    me_fn: Optional[Callable[[str], Awaitable[dict]]] = None,
) -> dict:
    """处理 osu! OAuth2 回调，校验 state 并标记 bind.verify = True。"""
    if not code or not state:
        raise ValueError("缺少 code 或 state 参数")

    state_doc = db_oauth_state.collection.find_one_and_delete({"_id": state})
    if not state_doc:
        raise ValueError("OAuth state 无效或已被使用")

    now = beijing_now()
    expires_at_str = state_doc.get("expires_at")
    if not expires_at_str or _parse_iso_dt(expires_at_str) < now:
        raise ValueError("OAuth state 已过期，请重新发起认证")

    qq_id = int(state_doc["qq_id"])
    redirect_uri = state_doc.get("redirect_uri") or config.osu_oauth_redirect_uri

    if exchange_fn is None or me_fn is None:
        from ATRIlib.API.PPYapiv2 import exchange_osu_oauth_code, get_oauth_me_osu

        if exchange_fn is None:
            exchange_fn = exchange_osu_oauth_code
        if me_fn is None:
            me_fn = get_oauth_me_osu

    token_data = await exchange_fn(
        code=code,
        client_id=config.osu_oauth_client_id,
        client_secret=config.osu_oauth_client_secret,
        redirect_uri=redirect_uri,
    )
    me_data = await me_fn(token_data["access_token"])

    osu_id = int(me_data["id"])
    expected_osu_id = state_doc.get("expected_osu_id")
    if expected_osu_id is None:
        raise ValueError("认证链接无效或已过期，请重新发起认证")

    current_bind = db_bind.find_one({"id": qq_id})
    if not current_bind or not current_bind.get("user_id"):
        raise ValueError("该 QQ 当前未绑定 osu! 账号，无法完成认证")

    current_bound_uid = int(current_bind["user_id"])
    if osu_id != int(expected_osu_id) or osu_id != current_bound_uid:
        raise ValueError(
            f"认证失败：当前登录的 osu! 账号 (uid: {osu_id}) 与该 QQ 绑定的账号 (uid: {current_bound_uid}) 不一致，请使用本人绑定的 osu! 账号登录"
        )

    from ATRIlib.bind import is_blacklisted

    if is_blacklisted(osu_id):
        raise ValueError("该 osu! 账号在黑名单中，无法绑定或认证")

    other_bind = db_bind.find_one({"user_id": osu_id})
    if other_bind is not None and int(other_bind.get("id")) != qq_id:
        raise ValueError("该 osu! 账号已被其他 QQ 绑定，请联系管理员解绑")

    now_iso = now.isoformat()
    update_user(me_data)
    update_db_bind(
        qq_id,
        me_data,
        verify=True,
        verified_osu_id=osu_id,
        verified_at=now_iso,
    )

    return {
        "qq_id": qq_id,
        "user_id": osu_id,
        "username": me_data.get("username") or "",
        "verify": True,
        "verified_at": now_iso,
    }
