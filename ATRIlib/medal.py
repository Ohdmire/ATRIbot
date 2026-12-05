import copy
import difflib
import json
import logging
import os
import re
from datetime import datetime

import aiohttp
import requests

from ATRIlib.Config import path_config
from ATRIlib.DB.Mongodb import db_medal, db_user
from ATRIlib.DB.pipeline_medal import (
    get_medal_list_from_db,
    get_user_special_medal_list_from_db,
)
from ATRIlib.DRAW.draw_medal_html import draw_medal_html
from ATRIlib.DRAW.draw_user_medals_html import draw_user_medals_html
from ATRIlib.TOOLS.Download import download_medal_async

OSEKAI_MEDALS_API = "https://inex.osekai.net/api/medals/get_all"
OSEKAI_MEDAL_ASSET_BASE_URL = "https://inex.osekai.net/assets/osu/web"
MEDAL_TRANSLATE_FIELDS = ("Description", "Instructions", "Solution")
_MEDAL_TRANSLATIONS_CACHE = None


def _load_medal_translations():
    global _MEDAL_TRANSLATIONS_CACHE
    if _MEDAL_TRANSLATIONS_CACHE is not None:
        return _MEDAL_TRANSLATIONS_CACHE

    trans_path = path_config.medal_translations_file_path
    if trans_path.exists():
        try:
            _MEDAL_TRANSLATIONS_CACHE = json.loads(trans_path.read_text(encoding="utf-8"))
            return _MEDAL_TRANSLATIONS_CACHE
        except Exception as e:
            logging.warning(f"读取本地 medal 翻译失败: {trans_path} {type(e)} {e}")

    _MEDAL_TRANSLATIONS_CACHE = {}
    return _MEDAL_TRANSLATIONS_CACHE


def _load_medals_from_file():
    data_path = path_config.medal_data_file_path
    if not data_path.exists():
        return []
    try:
        data = json.loads(data_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as e:
        logging.warning(f"读取本地 medals.json 失败: {data_path} {type(e)} {e}")
        return []


def _plain_text(value):
    if value is None:
        return None
    text = (
        str(value).replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    )
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() or None


def _translate_medal(medal):
    translated = copy.deepcopy(medal)
    translated.pop("_id", None)

    translations = _load_medal_translations()
    local_trans = translations.get(str(translated.get("Medal_ID"))) or {}

    name = _plain_text(translated.get("Name"))
    if name:
        translated_name = _plain_text(local_trans.get("Name"))
        if translated_name and translated_name != name:
            translated["Name"] = f"{name}（{translated_name}）"
        else:
            translated["Name"] = name

    for field in MEDAL_TRANSLATE_FIELDS:
        local_raw = local_trans.get(field)
        raw = translated.get(field)
        if field == "Solution":
            translated[field] = str(local_raw).strip() if local_raw and str(local_raw).strip() else (str(raw).strip() if raw is not None else None)
        else:
            local_text = _plain_text(local_raw)
            translated[field] = local_text if local_text else _plain_text(raw)

    return translated


def _ensure_local_medal_icon(medal, cache=True):
    medal_id = medal["Medal_ID"]
    local_icon = path_config.medal_path / f"{medal_id}.png"
    if cache and local_icon.exists() and local_icon.stat().st_size > 0:
        return

    link = medal.get("Link")
    if not link:
        if local_icon.exists() and local_icon.stat().st_size > 0:
            return
        raise FileNotFoundError(f"medal {medal_id} 没有 Link，无法下载图标")
    if not link.startswith(("http://", "https://")):
        link = f"{OSEKAI_MEDAL_ASSET_BASE_URL}/{link}"

    try:
        response = requests.get(link, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
        if response.status_code != 200 or not response.content:
            raise ValueError(f"HTTP {response.status_code}")
        path_config.medal_path.mkdir(parents=True, exist_ok=True)
        tmp_icon = local_icon.with_suffix(".png.tmp")
        tmp_icon.write_bytes(response.content)
        os.replace(tmp_icon, local_icon)
    except Exception as e:
        logging.warning(f"下载medal图标失败: {medal_id} {link} {type(e)} {e}")
        if local_icon.exists() and local_icon.stat().st_size > 0:
            logging.warning(f"保留现有medal图标缓存: {local_icon}")
            return
        raise FileNotFoundError(f"medal {medal_id} 图标不存在且下载失败: {link}") from e

    if not local_icon.exists():
        raise FileNotFoundError(f"medal {medal_id} 图标下载后仍不存在: {local_icon}")


def calculate_medal(medalid, cache=True):

    medalstrct = get_medal_list_from_db(int(medalid))
    if not medalstrct:
        medalstrct = [m for m in _load_medals_from_file() if m.get("Medal_ID") == int(medalid)]

    if not medalstrct:
        raise ValueError(f"无法在数据库中找到{medalid}的数据")

    medal = medalstrct[0]
    _ensure_local_medal_icon(medal, cache=cache)
    translated = _translate_medal(medal)

    raw = draw_medal_html(translated)

    return raw


def search_medal_by_name(name):
    query = str(name or "").strip()
    if not query:
        raise ValueError("medal_name 不能为空")

    medals = list(db_medal.find({}))
    if not medals:
        medals = _load_medals_from_file()
    if not medals:
        raise ValueError("medal 数据库为空，请先调用 medal/update")

    query_lower = query.lower()
    best_medal = None
    best_score = -1

    for medal in medals:
        medal_name = str(medal.get("Name") or "")
        medal_name_lower = medal_name.lower()
        if medal_name_lower == query_lower:
            return medal

        score = difflib.SequenceMatcher(None, query_lower, medal_name_lower).ratio()
        if query_lower in medal_name_lower:
            score += 0.5

        if score > best_score:
            best_score = score
            best_medal = medal

    if not best_medal:
        raise ValueError(f"没有找到匹配的 medal: {query}")

    return best_medal


def calculate_medal_search(name, cache=True):
    medal = search_medal_by_name(name)
    return calculate_medal(medal["Medal_ID"], cache)


async def calculate_medal_pr(user_id):

    userstruct = db_user.find_one({"id": user_id})

    if not userstruct:
        raise ValueError(f"无法在数据库中找到{user_id}的数据")

    achievements = sorted(
        userstruct.get("user_achievements") or [],
        key=lambda item: item.get("achieved_at") or "",
        reverse=True,
    )
    medals = []
    missing_downloads = []
    missing_ids = []
    seen_medal_ids = set()
    for item in achievements:
        medal_id = item.get("achievement_id")
        if not medal_id or medal_id in seen_medal_ids:
            continue
        seen_medal_ids.add(medal_id)

        medal = db_medal.find_one({"Medal_ID": medal_id})
        local_icon = path_config.medal_path / f"{medal_id}.png"
        if medal and not local_icon.exists():
            link = medal.get("Link")
            if link:
                if not link.startswith(("http://", "https://")):
                    link = f"{OSEKAI_MEDAL_ASSET_BASE_URL}/{link}"
                missing_downloads.append(link)
                missing_ids.append(medal_id)
        medals.append(
            {
                "id": medal_id,
                "name": medal.get("Name") if medal else None,
                "achieved_at": datetime.fromisoformat(
                    str(item["achieved_at"]).replace("Z", "+00:00")
                )
                .astimezone()
                .strftime("%Y-%m-%d %H:%M")
                if item.get("achieved_at")
                else None,
            }
        )

    if missing_downloads:
        await download_medal_async(missing_downloads, missing_ids)

    raw = await draw_user_medals_html(userstruct, medals)

    return raw


async def calculate_uu_medal(user_id):

    specialmedalprstrct = get_user_special_medal_list_from_db(user_id)

    medal_Value = {
        55: "🟢1*Pass",
        56: "🟢2*Pass",
        57: "🟢3*Pass",
        58: "🟢4*Pass",
        59: "🟢5*Pass",
        60: "🟢6*Pass",
        61: "🟢7*Pass",
        62: "🟢8*Pass",
        242: "🟢9*Pass",
        244: "🟢10*Pass",
        63: "🟡1*FC",
        64: "🟡2*FC",
        65: "🟡3*FC",
        66: "🟡4*FC",
        67: "🟡5*FC",
        68: "🟡6*FC",
        69: "🟡7*FC",
        70: "🟡8*FC",
        243: "🟡9*FC",
        245: "🟡10*FC",
    }

    result_dict = {}

    for i in specialmedalprstrct:
        result_dict[medal_Value[i["achievement_id"]]] = i["achieved_at"]

    return result_dict


async def calculate_special_medal(user_id):

    specialmedalprstrct = get_user_special_medal_list_from_db(user_id)

    pass_medal_Value = {
        55: "1",
        56: "2",
        57: "3",
        58: "4",
        59: "5",
        60: "6",
        61: "7",
        62: "8",
        242: "9",
        244: "10",
    }

    fc_medal_Value = {
        63: "1",
        64: "2",
        65: "3",
        66: "4",
        67: "5",
        68: "6",
        69: "7",
        70: "8",
        243: "9",
        245: "10",
    }

    result_pass_dict = {}
    result_fc_dict = {}

    for i in specialmedalprstrct:
        if i["achievement_id"] in pass_medal_Value:
            result_pass_dict[pass_medal_Value[i["achievement_id"]]] = i["achieved_at"]
        elif i["achievement_id"] in fc_medal_Value:
            result_fc_dict[fc_medal_Value[i["achievement_id"]]] = i["achieved_at"]

    return result_pass_dict, result_fc_dict


async def download_all_medals():
    headers = {"User-Agent": "Mozilla/5.0"}
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(
            OSEKAI_MEDALS_API, timeout=aiohttp.ClientTimeout(total=60)
        ) as response:
            if response.status != 200:
                logging.warning(
                    f"更新 medal 数据失败，HTTP 状态码非 200 ({response.status})，跳过写入"
                )
                raise ValueError(f"Osekai medals API 返回 HTTP {response.status}，未写入数据")
            payload = await response.json()

    medalstruct = payload.get("content")
    if not isinstance(medalstruct, list) or not medalstruct:
        raise ValueError("Osekai medals API 返回的数据中没有有效的 content 列表，未写入数据")

    path_config.medal_data_file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path_config.medal_data_file_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(medalstruct, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(tmp_path, path_config.medal_data_file_path)

    db_medal.drop()
    db_medal.insert_many(medalstruct)

    medals_urls = []
    medals_ids = []

    for medal in medalstruct:
        link = medal["Link"]
        if not link.startswith(("http://", "https://")):
            link = f"{OSEKAI_MEDAL_ASSET_BASE_URL}/{link}"
        medals_urls.append(link)
        medals_ids.append(medal["Medal_ID"])

    await download_medal_async(medals_urls, medals_ids)

    return f"updated {len(medalstruct)} medals"
