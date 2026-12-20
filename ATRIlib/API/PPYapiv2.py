import requests
import aiohttp
import asyncio
import functools
import logging
from urllib.parse import urlencode
from ATRIlib.Config.config import osuclientid, osuclientsecret

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

client_id = osuclientid
client_secret = osuclientsecret

# 获取访问令牌
token = None

# 定义headers
headers = {'Authorization': f'Bearer {token}','x-api-version':'20240529'}

# 定义一个全局信号量
semaphore = asyncio.Semaphore(1000)


class UserNotFound(Exception):
    """osu API 返回 404：用户不存在或已被封禁/限制。"""

    def __init__(self, key):
        self.key = key
        super().__init__(f"user not found: {key}")


class ScoreNotFound(Exception):
    """osu API 返回 404：成绩不存在。"""

    def __init__(self, score_id):
        self.score_id = score_id
        super().__init__(f"score not found: {score_id}")

def rate_limited(retries=3, delay=1, backoff=1):
    """
    Retry decorator with exponential backoff and rate limiting for async functions.

    Parameters:
    retries (int): Number of attempts.
    delay (int/float): Initial delay between attempts.
    backoff (int/float): Multiplier to increase the delay for each attempt.
    """

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            attempt = 0
            current_delay = delay
            async with semaphore:
                while attempt < retries:
                    try:
                        return await func(*args, **kwargs)
                    except (UserNotFound, ScoreNotFound):
                        raise
                    except Exception as e:
                        if attempt == retries - 1:
                            logger.error(f"Final attempt failed for {func.__name__} with args:<{args}>\n kwargs:<{kwargs}>\n")
                            raise ValueError(f"API访问失败,请稍后再试")
                        await asyncio.sleep(current_delay)
                        current_delay *= backoff  # Increase delay time
                        attempt += 1
                        logger.warning(f"Retrying {func.__name__} due to {e}... Attempt {attempt + 1}")

        return wrapper

    return decorator

def get_token():
    global token,headers
    url = 'https://osu.ppy.sh/oauth/token'
    data = {
        'client_id': client_id,
        'client_secret': client_secret,
        'grant_type': 'client_credentials',
        'scope': 'public'
    }
    response = requests.post(url, data=data)
    token = response.json()['access_token']
    headers = {'Authorization': f'Bearer {token}', 'x-api-version': '20240529'}

get_token()

@rate_limited()
async def get_user_info(osuname):
    url = f'https://osu.ppy.sh/api/v2/users/{osuname}/osu?key=username'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_user_info_fromid(osuid):
    url = f'https://osu.ppy.sh/api/v2/users/{osuid}/osu?key=id'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            if response.status == 404:
                raise UserNotFound(osuid)
            data = await response.json()
            return data

@rate_limited()
async def get_user_best_all_info(user_id):
    url = f'https://osu.ppy.sh/api/v2/users/{user_id}/scores/best?mode=osu&limit=100'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            if response.status == 404:
                raise UserNotFound(user_id)
            data = await response.json()
            return data

@rate_limited()
async def get_user_scores_info(user_id, beatmap_id):
    url = f'https://osu.ppy.sh/api/v2/beatmaps/{beatmap_id}/scores/users/{user_id}/all?mode=osu'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            try:
                data = data['scores']
            except:
                data = []
            return data

@rate_limited()
async def get_user_passrecent_info(user_id):
    url = f'https://osu.ppy.sh/api/v2/users/{user_id}/scores/recent?legacy_only=0&include_fails=0&mode=osu&limit=100'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_user_recent_info(user_id):
    url = f'https://osu.ppy.sh/api/v2/users/{user_id}/scores/recent?legacy_only=0&include_fails=1&mode=osu&limit=100'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_user_recentscore_info_stable(user_id):
    url = f'https://osu.ppy.sh/api/v2/users/{user_id}/scores/recent?legacy_only=1&include_fails=1&mode=osu&limit=100'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited(retries=3, delay=2, backoff=1)
async def get_score_by_id(score_id: int) -> dict:
    sid = int(score_id)
    urls = (
        f"https://osu.ppy.sh/api/v2/scores/{sid}",
        f"https://osu.ppy.sh/api/v2/scores/osu/{sid}",
    )
    async with aiohttp.ClientSession() as session:
        for idx, url in enumerate(urls):
            async with session.get(url, headers=headers) as response:
                if response.status == 404:
                    if idx == 0:
                        continue
                    raise ScoreNotFound(sid)
                if response.status != 200:
                    text = await response.text()
                    raise RuntimeError(
                        f"osu score API failed: HTTP {response.status} {text[:200]}"
                    )
                return await response.json()
    raise ScoreNotFound(sid)


@rate_limited()
async def get_beatmap_info(beatmap_id):
    url = f'https://osu.ppy.sh/api/v2/beatmaps/{beatmap_id}'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

async def get_most_played_beatmaps(user_id, played_count):
    @rate_limited()
    async def fetch_most_played(session, url, params):

        async with session.get(url, headers=headers, params=params) as response:
            return await response.json()

    results = []
    async with aiohttp.ClientSession() as session:
        for i in range(0, played_count, 100):
            url = f'https://osu.ppy.sh/api/v2/users/{user_id}/beatmapsets/most_played'
            params = {
                'mode': 'osu',
                'offset': i,
                'limit': 100,
            }
            result = await fetch_most_played(session, url, params)
            if result is not None:
                results.append(result)
    
    return results

@rate_limited()
async def get_changelog_list():
    url = f'https://osu.ppy.sh/api/v2/changelog'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_stable_changelog():
    url = f'https://osu.ppy.sh/api/v2/changelog?stream=stable40'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_lazer_changelog():
    url = f'https://osu.ppy.sh/api/v2/changelog?stream=lazer'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_tachyon_changelog():
    url = f'https://osu.ppy.sh/api/v2/changelog?stream=tachyon'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data


@rate_limited()
async def get_news_list(params=None):
    url = 'https://osu.ppy.sh/api/v2/news'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, params=params) as response:
            data = await response.json()
            return data

@rate_limited()
async def get_news_post(slug):
    url = f'https://osu.ppy.sh/api/v2/news/{slug}'

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers) as response:
            data = await response.json()
            return data


@rate_limited()
async def get_country_rankings(country="CN", page=1, mode="osu", ranking_type="performance"):
    url = f'https://osu.ppy.sh/api/v2/rankings/{mode}/{ranking_type}'
    params = {
        'country': country,
        'filter': 'all',
        'cursor[page]': page,
    }

    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, params=params) as response:
            if response.status != 200:
                text = await response.text()
                raise RuntimeError(
                    f"osu rankings API failed: HTTP {response.status} {text[:200]}"
                )
            return await response.json()


def build_osu_oauth_authorize_url(state, client_id, redirect_uri, scope="identify") -> str:
    params = urlencode({
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': scope,
        'state': state,
    })
    return f'https://osu.ppy.sh/oauth/authorize?{params}'


async def exchange_osu_oauth_code(code, client_id, client_secret, redirect_uri) -> dict:
    url = 'https://osu.ppy.sh/oauth/token'
    payload = {
        'client_id': client_id,
        'client_secret': client_secret,
        'code': code,
        'grant_type': 'authorization_code',
        'redirect_uri': redirect_uri,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(url, data=payload, timeout=aiohttp.ClientTimeout(total=20)) as response:
            data = await response.json(content_type=None)
            if response.status != 200 or 'access_token' not in data:
                raise ValueError(f"OAuth token 换取失败: HTTP {response.status} {data}")
            return data


async def get_oauth_me_osu(access_token: str) -> dict:
    url = 'https://osu.ppy.sh/api/v2/me/osu'
    oauth_headers = {
        'Authorization': f'Bearer {access_token}',
        'x-api-version': '20240529',
    }
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=oauth_headers, timeout=aiohttp.ClientTimeout(total=20)) as response:
            data = await response.json(content_type=None)
            if response.status != 200 or 'id' not in data:
                raise ValueError(f"获取 OAuth 用户信息失败: HTTP {response.status} {data}")
            return data
