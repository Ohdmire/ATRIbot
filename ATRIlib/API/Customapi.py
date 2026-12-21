import logging

import aiohttp
from aiohttp import ClientTimeout

logger = logging.getLogger(__name__)


async def get_beatmap_type(beatmap_id):
    url = "http://172.17.0.1:7777/predict"
    data = {"beatmap_ids": [beatmap_id]}

    # 设置总超时为 30 秒
    timeout = ClientTimeout(total=30)

    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=data) as response:
                if response.status != 200:
                    return None
                data = await response.json()
                return data
    except Exception as e:
        logger.warning("get_beatmap_type(%s) 请求失败: %s", beatmap_id, e)
        return None
