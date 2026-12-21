import logging

import aiohttp

logger = logging.getLogger(__name__)


async def _fetch_osudaily(query_type: str, value) -> str:
    url = f"https://osudaily.net/data/getPPRank.php?t={query_type}&v={value}&m=0"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(url) as response:
                response.raise_for_status()
                data = (await response.text()).strip()
    except Exception as e:
        logger.warning(f"osudaily 请求失败 ({query_type}={value}): {e}")
        raise ValueError("osudaily 接口请求失败，请稍后再试") from e

    if not data or not data.lstrip("-").isdigit():
        logger.warning(f"osudaily 返回异常内容 ({query_type}={value}): {data[:120]}")
        raise ValueError("osudaily 接口返回异常，请稍后再试")

    return data


async def get_rank_based_on_pp(pp):
    return await _fetch_osudaily("pp", pp)


async def get_pp_based_on_rank(rank):
    return await _fetch_osudaily("rank", rank)
