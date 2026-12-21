import asyncio
import logging
import time
from typing import Optional
from urllib.parse import quote, urlencode

import aiohttp
import requests

from ATRIlib.API.rate_limiter import (
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_NORMAL,
    AsyncRateLimiter,
    parse_retry_after,
    priority_context,
)
from ATRIlib.Config.config import (
    osu_api_low_priority_reserve,
    osu_api_max_concurrency,
    osu_api_rate_limit_burst,
    osu_api_rate_limit_per_min,
    osuclientid,
    osuclientsecret,
)

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

client_id = osuclientid
client_secret = osuclientsecret

API_VERSION = "20240529"
BASE_URL = "https://osu.ppy.sh"

# 访问令牌与请求头（与 osu_client 保持同步，兼容外部直接读取）
token: Optional[str] = None
headers = {"Authorization": f"Bearer {token}", "x-api-version": API_VERSION}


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


class OsuApiError(ValueError):
    """osu! API 请求失败异常（继承 ValueError 以兼容全局 400 异常处理及旧调用方）。"""


def _sync_module_token(new_token: Optional[str]) -> None:
    global token, headers
    token = new_token
    headers = {"Authorization": f"Bearer {token}", "x-api-version": API_VERSION}


class OsuApiClient:
    """统一的 osu! API v2 客户端，内置全局限速、持久 Session、单飞 Token 刷新与自动重试。"""

    BASE_URL = BASE_URL
    API_VERSION = API_VERSION
    TOKEN_REFRESH_BUFFER_SEC = 300.0

    def __init__(
        self,
        client_id: Optional[str],
        client_secret: Optional[str],
        limiter: Optional[AsyncRateLimiter] = None,
    ):
        self.client_id = client_id
        self.client_secret = client_secret
        self.limiter = limiter or AsyncRateLimiter(
            max_requests=osu_api_rate_limit_per_min,
            period=60.0,
            burst=osu_api_rate_limit_burst,
            max_concurrency=osu_api_max_concurrency,
            low_priority_reserve=osu_api_low_priority_reserve,
        )
        self.token: Optional[str] = None
        self.token_expires_at: float = 0.0

        self._session: Optional[aiohttp.ClientSession] = None
        self._session_loop: Optional[asyncio.AbstractEventLoop] = None
        self._token_lock: Optional[asyncio.Lock] = None
        self._token_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_session(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if (
            self._session is None
            or self._session.closed
            or self._session_loop is not loop
        ):
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30, connect=10),
                connector=aiohttp.TCPConnector(
                    limit=max(8, self.limiter.max_concurrency * 2)
                ),
            )
            self._session_loop = loop
        return self._session

    def _get_token_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._token_lock is None or self._token_lock_loop is not loop:
            self._token_lock = asyncio.Lock()
            self._token_lock_loop = loop
        return self._token_lock

    def _token_is_fresh(self) -> bool:
        return bool(
            self.token
            and time.monotonic() < (self.token_expires_at - self.TOKEN_REFRESH_BUFFER_SEC)
        )

    def _update_token(self, data: dict) -> str:
        new_token = data.get("access_token")
        if not new_token:
            raise OsuApiError(f"API访问失败: token 响应缺少 access_token: {data}")
        expires_in = float(data.get("expires_in") or 86400)
        self.token = new_token
        self.token_expires_at = time.monotonic() + max(60.0, expires_in)
        _sync_module_token(new_token)
        return new_token

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
        self._session_loop = None

    def refresh_token_sync(self) -> str:
        url = f"{self.BASE_URL}/oauth/token"
        payload = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "client_credentials",
            "scope": "public",
        }
        response = requests.post(url, data=payload, timeout=20)
        response.raise_for_status()
        return self._update_token(response.json())

    async def refresh_token(self, force: bool = True) -> str:
        lock = self._get_token_lock()
        async with lock:
            if not force and self._token_is_fresh():
                return self.token  # type: ignore[return-value]

            url = f"{self.BASE_URL}/oauth/token"
            payload = {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
                "scope": "public",
            }
            session = self._get_session()
            lease = None
            try:
                async with self.limiter.slot(priority=PRIORITY_HIGH) as lease:
                    async with session.post(
                        url,
                        data=payload,
                        timeout=aiohttp.ClientTimeout(total=20, connect=10),
                    ) as response:
                        if response.status in (401, 429):
                            await lease.refund()
                        data = await response.json(content_type=None)
                        if response.status != 200:
                            raise OsuApiError(
                                f"获取 osu! API token 失败: HTTP {response.status} {str(data)[:200]}"
                            )
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if lease is not None:
                    await lease.refund()
                raise
            return self._update_token(data)

    async def ensure_token(self) -> str:
        if self._token_is_fresh():
            return self.token  # type: ignore[return-value]
        return await self.refresh_token(force=False)

    async def _request(
        self,
        method: str,
        path_or_url: str,
        *,
        expect: str = "json",
        params: Optional[dict] = None,
        data: Optional[dict] = None,
        extra_headers: Optional[dict] = None,
        use_auth: bool = True,
        allow_404_json: bool = False,
        not_found_exc: Optional[Exception] = None,
        retries: int = 3,
        retry_delay: float = 1.5,
        backoff: float = 2.0,
        timeout: float = 30.0,
        priority: Optional[int] = None,
    ):
        url = (
            path_or_url
            if path_or_url.startswith(("http://", "https://"))
            else f"{self.BASE_URL}{path_or_url}"
        )
        refreshed_on_401 = False
        attempt = 0

        while attempt < retries:
            active_token: Optional[str] = None
            if use_auth:
                # 始终在进入 limiter.slot() 之前获取/刷新 token，避免并发上限为 1 时死锁
                active_token = await self.ensure_token()

            req_headers = {"x-api-version": self.API_VERSION}
            if use_auth and active_token:
                req_headers["Authorization"] = f"Bearer {active_token}"
            if extra_headers:
                req_headers.update(extra_headers)

            need_token_refresh = False
            need_penalize: Optional[float] = None
            transient_error: Optional[str] = None
            session = self._get_session()
            lease = None

            try:
                async with self.limiter.slot(priority=priority) as lease:
                    async with session.request(
                        method,
                        url,
                        params=params,
                        data=data,
                        headers=req_headers,
                        timeout=aiohttp.ClientTimeout(total=timeout, connect=10),
                    ) as response:
                        status = response.status
                        if status == 404:
                            if not_found_exc is not None:
                                raise not_found_exc
                            if allow_404_json and expect == "json":
                                try:
                                    return await response.json(content_type=None)
                                except Exception:
                                    return {}
                            raise OsuApiError(f"API访问失败: HTTP 404 for {url}")

                        if status == 401:
                            await lease.refund()
                            if use_auth and not refreshed_on_401:
                                need_token_refresh = True
                            else:
                                text = await response.text()
                                raise OsuApiError(
                                    f"API访问失败: HTTP {status} {text[:200]}"
                                )
                        elif status == 429:
                            await lease.refund()
                            need_penalize = parse_retry_after(
                                response.headers.get("Retry-After")
                            )
                            transient_error = f"HTTP 429 (Retry-After={need_penalize:.1f}s)"
                        elif 200 <= status < 300:
                            if expect == "bytes":
                                content = await response.read()
                                content_type = response.headers.get("content-type", "")
                                return content, content_type
                            return await response.json(content_type=None)
                        elif 400 <= status < 500:
                            text = await response.text()
                            raise OsuApiError(
                                f"API访问失败: HTTP {status} {text[:200]}"
                            )
                        else:
                            text = await response.text()
                            transient_error = f"HTTP {status} {text[:200]}"
            except (UserNotFound, ScoreNotFound, OsuApiError):
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if lease is not None:
                    await lease.refund()
                transient_error = f"{type(exc).__name__}: {exc}"

            if need_token_refresh:
                refreshed_on_401 = True
                logger.warning("osu! API returned 401 for %s, refreshing token...", url)
                await self.refresh_token(force=True)
                continue

            if need_penalize is not None:
                logger.warning(
                    "osu! API returned 429 for %s, penalizing globally for %.1fs (attempt %d/%d)",
                    url,
                    need_penalize,
                    attempt + 1,
                    retries,
                )
                await self.limiter.penalize(need_penalize)
                attempt += 1
                if attempt >= retries:
                    raise OsuApiError("API访问失败,请稍后再试")
                continue

            attempt += 1
            if attempt >= retries:
                logger.error(
                    "Final attempt failed for %s %s: %s",
                    method,
                    url,
                    transient_error,
                )
                raise OsuApiError("API访问失败,请稍后再试")

            sleep_sec = retry_delay * (backoff ** (attempt - 1))
            logger.warning(
                "Retrying %s %s in %.1fs due to %s... Attempt %d/%d",
                method,
                url,
                sleep_sec,
                transient_error,
                attempt + 1,
                retries,
            )
            await asyncio.sleep(sleep_sec)

        raise OsuApiError("API访问失败,请稍后再试")

    async def request_json(self, method: str, path_or_url: str, **kwargs):
        return await self._request(method, path_or_url, expect="json", **kwargs)

    async def request_bytes(self, method: str, path_or_url: str, **kwargs):
        return await self._request(method, path_or_url, expect="bytes", **kwargs)


osu_client = OsuApiClient(client_id=client_id, client_secret=client_secret)


def get_token() -> str:
    return osu_client.refresh_token_sync()


async def refresh_token(force: bool = True) -> str:
    return await osu_client.refresh_token(force=force)


async def ensure_token() -> str:
    return await osu_client.ensure_token()


async def close_client() -> None:
    await osu_client.close()


def get_rate_limiter() -> AsyncRateLimiter:
    return osu_client.limiter


async def get_user_info(osuname):
    encoded = quote(str(osuname), safe="")
    return await osu_client.request_json(
        "GET",
        f"/api/v2/users/{encoded}/osu",
        params={"key": "username"},
        allow_404_json=True,
    )


async def get_user_info_fromid(osuid):
    return await osu_client.request_json(
        "GET",
        f"/api/v2/users/{osuid}/osu",
        params={"key": "id"},
        not_found_exc=UserNotFound(osuid),
    )


async def get_user_best_all_info(user_id):
    return await osu_client.request_json(
        "GET",
        f"/api/v2/users/{user_id}/scores/best",
        params={"mode": "osu", "limit": 100},
        not_found_exc=UserNotFound(user_id),
    )


async def get_user_scores_info(user_id, beatmap_id):
    data = await osu_client.request_json(
        "GET",
        f"/api/v2/beatmaps/{beatmap_id}/scores/users/{user_id}/all",
        params={"mode": "osu"},
        allow_404_json=True,
    )
    if isinstance(data, dict) and isinstance(data.get("scores"), list):
        return data["scores"]
    return []


async def get_user_passrecent_info(user_id):
    return await osu_client.request_json(
        "GET",
        f"/api/v2/users/{user_id}/scores/recent",
        params={"legacy_only": 0, "include_fails": 0, "mode": "osu", "limit": 100},
    )


async def get_user_recent_info(user_id):
    return await osu_client.request_json(
        "GET",
        f"/api/v2/users/{user_id}/scores/recent",
        params={"legacy_only": 0, "include_fails": 1, "mode": "osu", "limit": 100},
    )


async def get_user_recentscore_info_stable(user_id):
    return await osu_client.request_json(
        "GET",
        f"/api/v2/users/{user_id}/scores/recent",
        params={"legacy_only": 1, "include_fails": 1, "mode": "osu", "limit": 100},
    )


async def get_score_by_id(score_id: int) -> dict:
    sid = int(score_id)
    for idx, path in enumerate((f"/api/v2/scores/{sid}", f"/api/v2/scores/osu/{sid}")):
        try:
            return await osu_client.request_json(
                "GET",
                path,
                not_found_exc=ScoreNotFound(sid),
                retries=3,
                retry_delay=2.0,
                backoff=1.0,
            )
        except ScoreNotFound:
            if idx == 0:
                continue
            raise
    raise ScoreNotFound(sid)


async def get_beatmap_info(beatmap_id):
    return await osu_client.request_json(
        "GET",
        f"/api/v2/beatmaps/{beatmap_id}",
        allow_404_json=True,
    )


async def get_most_played_beatmaps(user_id, played_count):
    results = []
    offsets = list(range(0, played_count, 100))
    if len(offsets) > 1:
        with priority_context(PRIORITY_LOW):
            for offset in offsets:
                result = await osu_client.request_json(
                    "GET",
                    f"/api/v2/users/{user_id}/beatmapsets/most_played",
                    params={"mode": "osu", "offset": offset, "limit": 100},
                )
                if result is not None:
                    results.append(result)
    else:
        for offset in offsets:
            result = await osu_client.request_json(
                "GET",
                f"/api/v2/users/{user_id}/beatmapsets/most_played",
                params={"mode": "osu", "offset": offset, "limit": 100},
            )
            if result is not None:
                results.append(result)
    return results


async def get_changelog_list():
    return await osu_client.request_json("GET", "/api/v2/changelog")


async def get_stable_changelog():
    return await osu_client.request_json(
        "GET", "/api/v2/changelog", params={"stream": "stable40"}
    )


async def get_lazer_changelog():
    return await osu_client.request_json(
        "GET", "/api/v2/changelog", params={"stream": "lazer"}
    )


async def get_tachyon_changelog():
    return await osu_client.request_json(
        "GET", "/api/v2/changelog", params={"stream": "tachyon"}
    )


async def get_news_list(params=None):
    return await osu_client.request_json("GET", "/api/v2/news", params=params)


async def get_news_post(slug):
    return await osu_client.request_json("GET", f"/api/v2/news/{slug}")


async def get_country_rankings(
    country="CN", page=1, mode="osu", ranking_type="performance"
):
    params = {
        "country": country,
        "filter": "all",
        "cursor[page]": page,
    }
    try:
        return await osu_client.request_json(
            "GET",
            f"/api/v2/rankings/{mode}/{ranking_type}",
            params=params,
        )
    except OsuApiError as exc:
        raise RuntimeError(f"osu rankings API failed: {exc}") from exc


def build_osu_oauth_authorize_url(
    state, client_id, redirect_uri, scope="identify"
) -> str:
    params = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope,
            "state": state,
        }
    )
    return f"{BASE_URL}/oauth/authorize?{params}"


async def exchange_osu_oauth_code(
    code, client_id, client_secret, redirect_uri
) -> dict:
    url = f"{BASE_URL}/oauth/token"
    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    session = osu_client._get_session()
    lease = None
    try:
        async with osu_client.limiter.slot(priority=PRIORITY_HIGH) as lease:
            async with session.post(
                url,
                data=payload,
                timeout=aiohttp.ClientTimeout(total=20, connect=10),
            ) as response:
                if response.status in (401, 429):
                    await lease.refund()
                data = await response.json(content_type=None)
                if response.status != 200 or "access_token" not in data:
                    raise ValueError(
                        f"OAuth token 换取失败: HTTP {response.status} {data}"
                    )
                return data
    except (aiohttp.ClientError, asyncio.TimeoutError):
        if lease is not None:
            await lease.refund()
        raise


async def get_oauth_me_osu(access_token: str) -> dict:
    url = f"{BASE_URL}/api/v2/me/osu"
    oauth_headers = {
        "Authorization": f"Bearer {access_token}",
        "x-api-version": API_VERSION,
    }
    session = osu_client._get_session()
    lease = None
    try:
        async with osu_client.limiter.slot(priority=PRIORITY_HIGH) as lease:
            async with session.get(
                url,
                headers=oauth_headers,
                timeout=aiohttp.ClientTimeout(total=20, connect=10),
            ) as response:
                if response.status in (401, 429):
                    await lease.refund()
                data = await response.json(content_type=None)
                if response.status != 200 or "id" not in data:
                    raise ValueError(
                        f"获取 OAuth 用户信息失败: HTTP {response.status} {data}"
                    )
                return data
    except (aiohttp.ClientError, asyncio.TimeoutError):
        if lease is not None:
            await lease.refund()
        raise


async def download_score_replay(score_id, bearer_token: Optional[str] = None) -> bytes:
    extra_headers = {"Accept": "application/octet-stream"}
    use_auth = bearer_token is None
    if bearer_token is not None:
        if not bearer_token:
            raise ValueError("API v2 token 不存在")
        extra_headers["Authorization"] = f"Bearer {bearer_token}"

    try:
        content, content_type = await osu_client.request_bytes(
            "GET",
            f"/api/v2/scores/{score_id}/download",
            extra_headers=extra_headers,
            use_auth=use_auth,
            not_found_exc=ValueError(f"score {score_id} 没有可下载 replay"),
            timeout=60.0,
        )
    except OsuApiError as exc:
        raise ValueError(f"API v2 replay 下载失败: {exc}") from exc

    if "text/html" in content_type:
        raise ValueError(f"API v2 replay 下载返回 HTML: score {score_id}")
    if not content:
        raise ValueError(f"score {score_id} API v2 replay 下载结果为空")
    return content
