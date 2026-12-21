import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("OSU_CLIENT_ID", "test_client")
os.environ.setdefault("OSU_CLIENT_SECRET", "test_secret")
os.environ.setdefault("MONGO_URI", "mongodb://localhost:27017/atri_unit_test_unused")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class FakeResponse:
    def __init__(self, status=200, json_data=None, text_data="", content=b"", headers=None):
        self.status = status
        self._json_data = json_data if json_data is not None else {}
        self._text_data = text_data
        self._content = content
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        return self._json_data

    async def text(self):
        return self._text_data

    async def read(self):
        return self._content


class FakeSession:
    def __init__(self, handler):
        self._handler = handler
        self.closed = False
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self._handler(method, url, kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    async def close(self):
        self.closed = True


class TestAsyncRateLimiter(unittest.TestCase):
    def test_parse_retry_after(self):
        from ATRIlib.API.rate_limiter import parse_retry_after

        self.assertEqual(parse_retry_after(None, default=10.0), 10.0)
        self.assertEqual(parse_retry_after("", default=7.0), 7.0)
        self.assertEqual(parse_retry_after("15"), 15.0)
        self.assertEqual(parse_retry_after("0.5", min_wait=2.0), 2.0)
        self.assertEqual(parse_retry_after("999", max_wait=60.0), 60.0)
        self.assertEqual(parse_retry_after("invalid", default=9.0), 9.0)

    def test_rolling_window_and_smooth_burst(self):
        from ATRIlib.API.rate_limiter import AsyncRateLimiter

        async def scenario():
            limiter = AsyncRateLimiter(max_requests=4, period=0.2, burst=2, max_concurrency=2)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            timestamps = []
            for _ in range(5):
                async with limiter.slot():
                    timestamps.append(loop.time() - t0)
            # First 2 can run immediately (burst=2); 3rd & 4th spaced by ~0.05s; 5th waits for rolling window (0.2s)
            self.assertLess(timestamps[1] - timestamps[0], 0.03)
            self.assertGreaterEqual(timestamps[2] - timestamps[1], 0.03)
            self.assertGreaterEqual(timestamps[4] - timestamps[0], 0.18)

        asyncio.run(scenario())

    def test_penalize_pauses_globally(self):
        from ATRIlib.API.rate_limiter import AsyncRateLimiter

        async def scenario():
            limiter = AsyncRateLimiter(max_requests=60, period=60.0, burst=5, max_concurrency=4)
            await limiter.penalize(0.15)
            loop = asyncio.get_running_loop()
            start = loop.time()
            async with limiter.slot():
                elapsed = loop.time() - start
            self.assertGreaterEqual(elapsed, 0.12)

        asyncio.run(scenario())

    def test_priority_preemption(self):
        from ATRIlib.API.rate_limiter import (
            PRIORITY_HIGH,
            PRIORITY_LOW,
            AsyncRateLimiter,
            priority_context,
        )

        async def scenario():
            # period=0.18, max_requests=3 => refill every 0.06s
            limiter = AsyncRateLimiter(max_requests=3, period=0.18, burst=1, max_concurrency=1)
            order = []

            async def worker(name, prio):
                with priority_context(prio):
                    async with limiter.slot():
                        order.append(name)

            # Consume initial burst token
            async with limiter.slot():
                pass

            t_low1 = asyncio.create_task(worker("low1", PRIORITY_LOW))
            t_low2 = asyncio.create_task(worker("low2", PRIORITY_LOW))
            await asyncio.sleep(0.01)
            t_high = asyncio.create_task(worker("high", PRIORITY_HIGH))
            await asyncio.gather(t_low1, t_low2, t_high)

            self.assertEqual(order[0], "high")

        asyncio.run(scenario())

    def test_cancellation_and_multi_loop_safety(self):
        from ATRIlib.API.rate_limiter import AsyncRateLimiter

        limiter = AsyncRateLimiter(max_requests=2, period=0.5, burst=1, max_concurrency=1)

        async def run_once():
            async with limiter.slot():
                pass
            waiter = asyncio.create_task(limiter.acquire())
            await asyncio.sleep(0.01)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter
            stats = limiter.get_stats()
            self.assertEqual(stats["waiting_count"], 0)

        asyncio.run(run_once())
        # Running on a brand-new event loop must work seamlessly
        asyncio.run(run_once())


class TestPPYapiv2Client(unittest.TestCase):
    def test_import_does_not_fetch_token(self):
        with patch("requests.post") as mock_post:
            import ATRIlib.API.PPYapiv2 as ppy

            self.assertEqual(mock_post.call_count, 0)
            self.assertIsNotNone(ppy.osu_client)

    def test_single_flight_token_and_401_retry_and_max_concurrency_1(self):
        import ATRIlib.API.PPYapiv2 as ppy
        from ATRIlib.API.rate_limiter import AsyncRateLimiter

        async def scenario():
            token_count = 0
            api_calls = 0

            def handler(method, url, kwargs):
                nonlocal token_count, api_calls
                if url.endswith("/oauth/token"):
                    token_count += 1
                    return FakeResponse(200, json_data={"access_token": f"tok-{token_count}", "expires_in": 3600})
                api_calls += 1
                auth = kwargs.get("headers", {}).get("Authorization", "")
                if api_calls == 1 and auth == "Bearer tok-1":
                    return FakeResponse(401, json_data={"error": "unauth"})
                return FakeResponse(200, json_data={"id": 42, "auth": auth})

            limiter = AsyncRateLimiter(max_requests=600, period=60.0, burst=20, max_concurrency=1)
            client = ppy.OsuApiClient("cid", "csec", limiter=limiter)
            fake_session = FakeSession(handler)
            client._get_session = lambda: fake_session

            # Single-flight token refresh under concurrent ensure_token
            toks = await asyncio.gather(client.ensure_token(), client.ensure_token(), client.ensure_token())
            self.assertEqual(toks, ["tok-1", "tok-1", "tok-1"])
            self.assertEqual(token_count, 1)

            # 401 refreshes token outside limiter.slot() (no deadlock even with max_concurrency=1)
            res = await client.request_json("GET", "/api/v2/users/42/osu")
            self.assertEqual(res["id"], 42)
            self.assertEqual(res["auth"], "Bearer tok-2")
            self.assertEqual(token_count, 2)
            self.assertEqual(ppy.token, "tok-2")
            self.assertEqual(ppy.headers["Authorization"], "Bearer tok-2")

        asyncio.run(scenario())

    def test_429_penalizes_and_retries(self):
        import ATRIlib.API.PPYapiv2 as ppy
        from ATRIlib.API.rate_limiter import AsyncRateLimiter

        async def scenario():
            attempts = 0

            def handler(method, url, kwargs):
                nonlocal attempts
                if url.endswith("/oauth/token"):
                    return FakeResponse(200, json_data={"access_token": "tok", "expires_in": 3600})
                attempts += 1
                if attempts == 1:
                    return FakeResponse(429, headers={"Retry-After": "3"})
                return FakeResponse(200, json_data={"ok": True})

            limiter = AsyncRateLimiter(max_requests=60, period=60.0, burst=5, max_concurrency=2)
            limiter.penalize = AsyncMock()
            client = ppy.OsuApiClient("cid", "csec", limiter=limiter)
            client._get_session = lambda: FakeSession(handler)

            res = await client.request_json("GET", "/api/v2/beatmaps/1")
            self.assertEqual(res, {"ok": True})
            self.assertEqual(attempts, 2)
            limiter.penalize.assert_awaited_once_with(3.0)

        asyncio.run(scenario())

    def test_404_semantics_and_score_fallback_and_replay_download(self):
        import ATRIlib.API.PPYapiv2 as ppy
        from ATRIlib.API.rate_limiter import AsyncRateLimiter
        from ATRIlib.TOOLS import Download

        async def scenario():
            def handler(method, url, kwargs):
                if url.endswith("/oauth/token"):
                    return FakeResponse(200, json_data={"access_token": "tok", "expires_in": 3600})
                if "/users/missing_name/osu" in url:
                    return FakeResponse(404, json_data={"error": "not found"})
                if "/users/999/osu" in url:
                    return FakeResponse(404, json_data={})
                if "/beatmaps/123" in url and "/scores/" not in url:
                    return FakeResponse(404, json_data={"error": "Specified beatmap difficulty couldn't be found."})
                if "/beatmaps/123/scores/users/456/all" in url:
                    return FakeResponse(404, json_data={})
                if url.endswith("/api/v2/scores/777"):
                    return FakeResponse(404, json_data={})
                if url.endswith("/api/v2/scores/osu/777"):
                    return FakeResponse(200, json_data={"id": 777, "pp": 500})
                if url.endswith("/api/v2/scores/888/download"):
                    return FakeResponse(200, content=b"REPLAYDATA", headers={"content-type": "application/octet-stream"})
                if "/rankings/osu/performance" in url:
                    return FakeResponse(500, text_data="boom")
                return FakeResponse(200, json_data={})

            limiter = AsyncRateLimiter(max_requests=600, period=60.0, burst=50, max_concurrency=4)
            client = ppy.OsuApiClient("cid", "csec", limiter=limiter)
            client._get_session = lambda: FakeSession(handler)

            with patch.object(ppy, "osu_client", client):
                u = await ppy.get_user_info("missing_name")
                self.assertNotIn("id", u)

                with self.assertRaises(ppy.UserNotFound):
                    await ppy.get_user_info_fromid(999)

                bm = await ppy.get_beatmap_info(123)
                self.assertEqual(bm, {"error": "Specified beatmap difficulty couldn't be found."})

                scores = await ppy.get_user_scores_info(456, 123)
                self.assertEqual(scores, [])

                sc = await ppy.get_score_by_id(777)
                self.assertEqual(sc["id"], 777)

                with tempfile.TemporaryDirectory() as td:
                    out = Path(td) / "888.osr"
                    await Download.download_replay_file_from_api(888, out, bearer_token=None)
                    self.assertEqual(out.read_bytes(), b"REPLAYDATA")

                with patch("asyncio.sleep", new=AsyncMock()):
                    with self.assertRaises(RuntimeError):
                        await ppy.get_country_rankings()

        asyncio.run(scenario())

    def test_interactive_cuts_in_immediately_without_waiting_during_low_priority_batch(self):
        from ATRIlib.API.rate_limiter import (
            PRIORITY_LOW,
            PRIORITY_NORMAL,
            AsyncRateLimiter,
            priority_context,
        )

        async def scenario():
            # max_requests=10/0.5s (refill every 0.05s), burst=4, max_concurrency=4, low_priority_reserve=3
            # => low priority can only use up to 7/window, keeps 3 burst tokens & 2 concurrency slots open
            limiter = AsyncRateLimiter(
                max_requests=10,
                period=0.5,
                burst=4,
                max_concurrency=4,
                low_priority_reserve=3,
            )
            self.assertEqual(limiter.low_max_concurrency, 2)

            loop = asyncio.get_running_loop()
            all_timestamps = []
            stop_batch = asyncio.Event()
            low_active = 0
            low_peak = 0
            low_started = asyncio.Event()

            async def low_worker():
                nonlocal low_active, low_peak
                with priority_context(PRIORITY_LOW):
                    while not stop_batch.is_set():
                        async with limiter.slot():
                            all_timestamps.append(loop.time())
                            low_active += 1
                            low_peak = max(low_peak, low_active)
                            low_started.set()
                            await asyncio.sleep(0.02)
                            low_active -= 1

            # Spawn 4 competing low-priority workers to verify low_max_concurrency cap (2)
            low_tasks = [asyncio.create_task(low_worker()) for _ in range(4)]
            await low_started.wait()
            # Let batch consume its share and actively wait/pace
            await asyncio.sleep(0.18)

            # Fire 3 interactive user queries mid-batch; each should jump straight in with near-zero wait
            interactive_waits = []
            for _ in range(3):
                t0 = loop.time()
                with priority_context(PRIORITY_NORMAL):
                    async with limiter.slot():
                        wait_sec = loop.time() - t0
                        all_timestamps.append(loop.time())
                        interactive_waits.append(wait_sec)

            stop_batch.set()
            await asyncio.gather(*low_tasks)

            # Every interactive query cut in immediately (< 0.05s pacing interval)
            for w in interactive_waits:
                self.assertLess(w, 0.05, f"interactive query waited too long: {w:.4f}s")

            # Low-priority concurrency never exceeded low_max_concurrency (2)
            self.assertLessEqual(low_peak, 2)

            # Rolling window cap strictly respected across both priorities
            for i, ts in enumerate(all_timestamps):
                in_window = sum(1 for t in all_timestamps if ts - 0.5 < t <= ts)
                self.assertLessEqual(in_window, 10, f"rolling window exceeded at index {i}: {in_window}")

        asyncio.run(scenario())

    def test_refund_policy_plan_a(self):
        import aiohttp
        import ATRIlib.API.PPYapiv2 as ppy
        from ATRIlib.API.rate_limiter import AsyncRateLimiter

        async def scenario():
            # 1. Lease refund is idempotent & does not restore tokens during active cooldown
            limiter = AsyncRateLimiter(max_requests=10, period=60.0, burst=5, max_concurrency=4)
            async with limiter.slot() as lease:
                self.assertEqual(limiter.get_stats()["recent_requests"], 1)
                await lease.refund()
                await lease.refund()  # idempotent
            self.assertEqual(limiter.get_stats()["recent_requests"], 0)

            async with limiter.slot() as lease2:
                await limiter.penalize(5.0)
                await lease2.refund()
                self.assertEqual(limiter.get_stats()["recent_requests"], 0)
                # Must NOT restore +1.0 token during active cooldown (only negligible clock drift allowed)
                self.assertLess(limiter._tokens, 0.1)

            # 2. Client refunds 401, 429 (still penalizing), and transport errors; keeps 200, 404, 500
            limiter2 = AsyncRateLimiter(max_requests=60, period=60.0, burst=20, max_concurrency=4)
            limiter2.penalize = AsyncMock()
            client = ppy.OsuApiClient("cid", "csec", limiter=limiter2)
            client.token = "tok"
            client.token_expires_at = 10**12

            seq = iter([
                FakeResponse(401, json_data={}),          # refunded
                FakeResponse(200, json_data={"ok": 1}),   # kept
                FakeResponse(429, headers={"Retry-After": "3"}),  # refunded + penalized
                FakeResponse(200, json_data={"ok": 2}),   # kept
                "conn_error",                              # refunded
                FakeResponse(404, json_data={}),          # kept
                FakeResponse(500, text_data="err"),       # kept
                FakeResponse(200, json_data={"ok": 3}),   # kept
            ])

            class ErrCtx:
                async def __aenter__(self):
                    raise aiohttp.ClientConnectionError("boom")

                async def __aexit__(self, *args):
                    return False

            def handler(method, url, kwargs):
                if url.endswith("/oauth/token"):
                    return FakeResponse(200, json_data={"access_token": "tok2", "expires_in": 3600})
                item = next(seq)
                if item == "conn_error":
                    return ErrCtx()
                return item

            client._get_session = lambda: FakeSession(handler)

            with patch("asyncio.sleep", new=AsyncMock()):
                # 401 -> refresh token (200, +1) -> retry (200, +1)
                self.assertEqual(await client.request_json("GET", "/api/v2/a"), {"ok": 1})
                # 429 (refunded, +0; penalized) -> retry (200, +1)
                self.assertEqual(await client.request_json("GET", "/api/v2/b"), {"ok": 2})
                # conn_error (refunded, +0) -> 404 (kept, +1)
                with self.assertRaises(ppy.OsuApiError):
                    await client.request_json("GET", "/api/v2/c")
                # 500 (kept, +1) -> 200 (kept, +1)
                self.assertEqual(await client.request_json("GET", "/api/v2/d"), {"ok": 3})

            limiter2.penalize.assert_awaited_once_with(3.0)
            # Counted: token refresh (1) + 200 (3) + 404 (1) + 500 (1) = 6; refunded: 401, 429, conn_error
            self.assertEqual(limiter2.get_stats()["recent_requests"], 6)

        asyncio.run(scenario())


class TestJobsBatch(unittest.TestCase):
    def test_multi_update_uses_priority_low_and_handles_banned(self):
        import ATRIlib.TASKS.Jobs as jobs_mod
        from ATRIlib.API.PPYapiv2 import UserNotFound
        from ATRIlib.API.rate_limiter import PRIORITY_LOW, get_current_priority

        seen_priorities = []

        async def fake_get_user(uid):
            seen_priorities.append(get_current_priority())
            if uid == 2:
                raise UserNotFound(uid)
            return {"id": uid, "username": f"u{uid}"}

        async def scenario():
            with patch.object(jobs_mod, "get_user_info_fromid", side_effect=fake_get_user), \
                 patch.object(jobs_mod, "update_user") as mock_update, \
                 patch.object(jobs_mod, "db_user") as mock_db_user, \
                 patch.object(jobs_mod, "add_banned_user") as mock_ban:
                mock_db_user.find_one.return_value = {"username": "banned_u"}
                summary = await jobs_mod.multi_update_users_info_async([1, 2, 3])

            self.assertIn("共遍历3个用户info", summary)
            self.assertIn("失败1个", summary)
            self.assertEqual(mock_update.call_count, 2)
            mock_ban.assert_called_once_with(2, "banned_u")
            self.assertEqual(seen_priorities, [PRIORITY_LOW, PRIORITY_LOW, PRIORITY_LOW])

        asyncio.run(scenario())

    def test_all_traversals_run_under_priority_low(self):
        import ATRIlib.API.PPYapiv2 as ppy
        import ATRIlib.Manager.CN1000Manager as cn_mod
        import ATRIlib.Manager.RenderQueueManager as rq_mod
        import ATRIlib.myjobs as myjobs_mod
        from ATRIlib.API.rate_limiter import PRIORITY_LOW, get_current_priority

        async def scenario():
            # 1. get_most_played_beatmaps (>100 => multi-page traversal) uses PRIORITY_LOW
            mp_priorities = []

            async def fake_req_json(method, path, **kwargs):
                mp_priorities.append(get_current_priority())
                return []

            with patch.object(ppy.osu_client, "request_json", side_effect=fake_req_json):
                await ppy.get_most_played_beatmaps(123, 250)
            self.assertEqual(mp_priorities, [PRIORITY_LOW, PRIORITY_LOW, PRIORITY_LOW])

            # 2. CN1000Manager.sync_cn1000 uses PRIORITY_LOW even with custom fetch_page_fn
            cn_priorities = []

            async def fake_fetch_page(page):
                cn_priorities.append(get_current_priority())
                return {
                    "ranking": [
                        {
                            "user": {"id": 1000 + i, "username": f"u{i}", "avatar_url": "", "country_code": "CN"},
                            "global_rank": i + 1,
                            "pp": 5000.0 - i,
                        }
                        for i in range(50)
                    ]
                }

            fake_cn_col = MagicMock()
            fake_cn_col.count_documents.return_value = 1000
            fake_wm_col = MagicMock()
            with patch.object(cn_mod, "db_cn1000", MagicMock(collection=fake_cn_col)), \
                 patch.object(cn_mod, "db_render_watermark", MagicMock(collection=fake_wm_col)):
                await cn_mod.sync_cn1000(full_refresh=False, boundary_pages=(20,), fetch_page_fn=fake_fetch_page)
            self.assertEqual(cn_priorities, [PRIORITY_LOW])

            # 3. myjobs wrappers enter PRIORITY_LOW before delegating
            myjobs_priorities = []

            async def fake_multi_bp(ids):
                myjobs_priorities.append(get_current_priority())
                return "ok"

            with patch.object(myjobs_mod, "get_remaining_cn1000_user_ids_for_bp", return_value=[1, 2]), \
                 patch.object(myjobs_mod, "multi_update_users_bps_async", side_effect=fake_multi_bp):
                await myjobs_mod.job_update_cn1000_remaining_bps.__wrapped__(force=True)
            self.assertEqual(myjobs_priorities, [PRIORITY_LOW])

            # 4. RenderQueueManager.rescan_cached_bp1_for_watermark traverses under PRIORITY_LOW
            rq_priorities = []

            async def fake_lookup(score_id):
                rq_priorities.append(get_current_priority())
                return None, "not_found"

            fake_bp_col = MagicMock()
            fake_bp_col.find.return_value = [
                {"id": 1, "bps": [999], "bps_createdate": ["2026-12-21T00:00:00Z"]}
            ]
            fake_cn = MagicMock()
            fake_cn.collection.find.return_value = [{"user_id": 1}]
            fake_bind = MagicMock()
            fake_bind.collection.find.return_value = []
            with patch.object(rq_mod, "get_watermark", return_value={"watermark_date": "2026-12-20"}), \
                 patch.object(rq_mod, "db_cn1000", fake_cn), \
                 patch.object(rq_mod, "db_bind", fake_bind), \
                 patch.object(rq_mod, "db_bp", MagicMock(collection=fake_bp_col)), \
                 patch.object(rq_mod, "check_user_eligibility", return_value={"eligible": True, "pool_source": "cn1000", "is_verified": False}), \
                 patch.object(rq_mod, "score_exists_anywhere", return_value=None), \
                 patch.object(rq_mod, "lookup_score_for_render", side_effect=fake_lookup):
                await rq_mod.rescan_cached_bp1_for_watermark("2026-12-20")
            self.assertEqual(rq_priorities, [PRIORITY_LOW])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
