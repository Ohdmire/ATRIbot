import asyncio
import logging.config
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("OSU_CLIENT_ID", "test_client")
os.environ.setdefault("OSU_CLIENT_SECRET", "test_secret")
os.environ.setdefault("MONGO_URI", "mongodb://localhost:27017/atri_unit_test_unused")
os.environ.setdefault("OSU_OAUTH_REDIRECT_URI", "https://example.com/oauth/osu/callback")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ATRIlib.DB import pipeline_yearly as py_mod
from ATRIlib import yearly as yearly_mod
import ATRIproxy

BJ = py_mod.BEIJING_TZ


class TestYearlyOpenWindow(unittest.TestCase):
    def test_is_yearly_open_boundaries(self):
        cases = [
            (datetime(2026, 12, 23, 23, 59, 59, tzinfo=BJ), False),
            (datetime(2026, 12, 24, 0, 0, 0, tzinfo=BJ), True),
            (datetime(2026, 12, 31, 23, 59, 59, tzinfo=BJ), True),
            (datetime(2027, 1, 1, 0, 0, 0, tzinfo=BJ), True),
            (datetime(2027, 1, 7, 23, 59, 59, tzinfo=BJ), True),
            (datetime(2027, 1, 8, 0, 0, 0, tzinfo=BJ), False),
            # UTC 2026-12-23T16:00:00Z == BJ 2026-12-24 00:00:00
            (datetime(2026, 12, 23, 16, 0, 0, tzinfo=timezone.utc), True),
            # UTC 2027-01-07T16:00:00Z == BJ 2027-01-08 00:00:00
            (datetime(2027, 1, 7, 16, 0, 0, tzinfo=timezone.utc), False),
            # Naive datetimes treated as Beijing time
            (datetime(2026, 12, 24, 8, 30, 0), True),
            (datetime(2027, 1, 8, 0, 0, 0), False),
        ]
        for dt, expected in cases:
            with self.subTest(dt=dt):
                self.assertEqual(py_mod.is_yearly_open(dt), expected)

    def test_get_yearly_target_year(self):
        cases = [
            (datetime(2026, 12, 24, 0, 0, 0, tzinfo=BJ), 2026),
            (datetime(2026, 12, 31, 23, 59, 59, tzinfo=BJ), 2026),
            (datetime(2027, 1, 1, 0, 0, 0, tzinfo=BJ), 2026),
            (datetime(2027, 1, 7, 23, 59, 59, tzinfo=BJ), 2026),
            (datetime(2027, 1, 8, 0, 0, 0, tzinfo=BJ), 2027),
        ]
        for dt, expected in cases:
            with self.subTest(dt=dt):
                self.assertEqual(py_mod.get_yearly_target_year(dt), expected)

    def test_is_yearly_precompute_open_boundaries(self):
        cases = [
            (datetime(2026, 12, 23, 23, 59, 59, tzinfo=BJ), False),
            (datetime(2026, 12, 24, 0, 0, 0, tzinfo=BJ), True),
            (datetime(2026, 12, 31, 23, 59, 59, tzinfo=BJ), True),
            (datetime(2027, 1, 1, 8, 30, 0, tzinfo=BJ), True),
            (datetime(2027, 1, 1, 23, 59, 59, tzinfo=BJ), True),
            (datetime(2027, 1, 2, 0, 0, 0, tzinfo=BJ), False),
            (datetime(2027, 1, 7, 8, 30, 0, tzinfo=BJ), False),
        ]
        for dt, expected in cases:
            with self.subTest(dt=dt):
                self.assertEqual(py_mod.is_yearly_precompute_open(dt), expected)

    def test_precompute_if_open_guards_and_target_year(self):
        with patch.object(py_mod, "precompute_yearly_stats", return_value=42) as mock_precompute:
            for dt in (
                datetime(2026, 12, 23, 8, 30, tzinfo=BJ),
                datetime(2027, 1, 2, 8, 30, tzinfo=BJ),
                datetime(2027, 1, 7, 8, 30, tzinfo=BJ),
                datetime(2027, 1, 8, 8, 30, tzinfo=BJ),
            ):
                self.assertEqual(
                    py_mod.precompute_yearly_stats_if_open(workers=2, now=dt),
                    0,
                )
            mock_precompute.assert_not_called()

            for dt in (
                datetime(2026, 12, 24, 8, 30, tzinfo=BJ),
                datetime(2026, 12, 31, 8, 30, tzinfo=BJ),
                datetime(2027, 1, 1, 8, 30, tzinfo=BJ),
            ):
                mock_precompute.reset_mock()
                res = py_mod.precompute_yearly_stats_if_open(workers=2, now=dt)
                self.assertEqual(res, 42)
                mock_precompute.assert_called_once_with(user_ids=None, workers=2, year=2026)

    def test_get_user_yearly_pass_stats_forwards_year_on_refresh(self):
        fake_collection = MagicMock()
        fake_collection.find_one.return_value = None
        with patch.object(py_mod.db_yearly_stats, "collection", fake_collection), \
             patch.object(py_mod, "refresh_user_yearly_stats", return_value={"mods": []}) as mock_refresh:
            res = py_mod.get_user_yearly_pass_stats(123, year=2026)
            fake_collection.find_one.assert_called_once_with(
                {"_id": "123_2026"},
                {"maps": 0, "mods": {"$slice": 8}},
            )
            mock_refresh.assert_called_once_with(123, year=2026)
            self.assertEqual(res, {"mods": []})


class TestYearlyEndpointsAndCache(unittest.TestCase):
    def test_yearly_module_closed_window_rejects_without_db_calls(self):
        closed_dt = datetime(2027, 1, 8, 0, 0, 0, tzinfo=BJ)
        userstruct = {"id": 123, "username": "ATRI"}

        with patch.object(yearly_mod, "get_user_yearly_pass_stats") as mock_user_stats, \
             patch.object(yearly_mod, "refresh_user_yearly_stats") as mock_refresh_stats, \
             patch.object(yearly_mod, "get_group_user_ids") as mock_group_ids, \
             patch.object(yearly_mod, "get_group_yearly_pass_stats") as mock_group_stats:
            for coro in (
                yearly_mod.calculate_user_yearly(userstruct, now=closed_dt),
                yearly_mod.refresh_user_yearly(userstruct, now=closed_dt),
                yearly_mod.calculate_group_yearly(456, now=closed_dt),
            ):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(coro)
                self.assertEqual(str(ctx.exception), py_mod.YEARLY_CLOSED_MESSAGE)

            mock_user_stats.assert_not_called()
            mock_refresh_stats.assert_not_called()
            mock_group_ids.assert_not_called()
            mock_group_stats.assert_not_called()

    def test_yearly_module_cross_year_uses_previous_year_and_cache_name(self):
        jan3 = datetime(2027, 1, 3, 12, 0, 0, tzinfo=BJ)
        userstruct = {"id": 123, "username": "ATRI"}

        expected_user_cache = Path(yearly_mod.path_config.yearly_result_path) / "user_123_2026_20270103.jpg"
        expected_group_cache = Path(yearly_mod.path_config.yearly_result_path) / "group_456_2026_20270103.jpg"
        self.assertEqual(yearly_mod._cache_path("user", 123, now=jan3), expected_user_cache)
        self.assertEqual(yearly_mod._cache_path("group", 456, now=jan3), expected_group_cache)

        raw_user = {
            "summary": [{"count": 0}],
        }
        with patch.object(yearly_mod, "get_user_yearly_pass_stats", return_value=raw_user) as mock_user_stats, \
             patch.object(yearly_mod, "refresh_user_yearly_stats") as mock_refresh_stats, \
             patch.object(yearly_mod, "get_group_user_ids", return_value=[123]), \
             patch.object(yearly_mod, "get_group_yearly_pass_stats", return_value=raw_user) as mock_group_stats:
            with patch.object(Path, "exists", return_value=False):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(yearly_mod.calculate_user_yearly(userstruct, now=jan3))
                self.assertIn("2026年", str(ctx.exception))
                mock_user_stats.assert_called_once_with(123, year=2026)

                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(yearly_mod.refresh_user_yearly(userstruct, now=jan3))
                self.assertIn("2026年", str(ctx.exception))
                mock_refresh_stats.assert_called_once_with(123, 2026)

                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(yearly_mod.calculate_group_yearly(456, now=jan3))
                self.assertIn("2026年", str(ctx.exception))
                mock_group_stats.assert_called_once_with([123], year=2026)

    def test_yearly_proxy_rejects_outside_window_before_user_lookup(self):
        with patch.object(ATRIproxy, "ensure_yearly_open", side_effect=ValueError(py_mod.YEARLY_CLOSED_MESSAGE)) as mock_guard, \
             patch.object(ATRIproxy, "get_userstruct_automatically", new_callable=AsyncMock) as mock_lookup, \
             patch.object(ATRIproxy, "calculate_user_yearly", new_callable=AsyncMock) as mock_user, \
             patch.object(ATRIproxy, "refresh_user_yearly", new_callable=AsyncMock) as mock_refresh, \
             patch.object(ATRIproxy, "calculate_group_yearly", new_callable=AsyncMock) as mock_group:
            for coro in (
                ATRIproxy.format_yearly(1, "ATRI"),
                ATRIproxy.refresh_yearly(1, "ATRI"),
                ATRIproxy.format_yearly_group(2),
            ):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(coro)
                self.assertEqual(str(ctx.exception), py_mod.YEARLY_CLOSED_MESSAGE)

            self.assertEqual(mock_guard.call_count, 3)
            mock_lookup.assert_not_called()
            mock_user.assert_not_called()
            mock_refresh.assert_not_called()
            mock_group.assert_not_called()


class TestYearlySchedulerTrigger(unittest.TestCase):
    def test_main_yearly_precompute_trigger_fire_times(self):
        with patch.object(logging.config, "fileConfig"):
            if "main" in sys.modules:
                main_mod = sys.modules["main"]
            else:
                import main as main_mod

        trigger = main_mod.build_yearly_precompute_trigger()
        cur = datetime(2026, 12, 23, 0, 0, 0, tzinfo=BJ)
        fires = []
        for _ in range(10):
            nxt = trigger.get_next_fire_time(None if not fires else fires[-1], cur)
            fires.append(nxt)
            cur = nxt + timedelta(seconds=1)

        expected = [
            datetime(2026, 12, d, 8, 30, 0, tzinfo=BJ) for d in range(24, 32)
        ] + [
            datetime(2027, 1, 1, 8, 30, 0, tzinfo=BJ),
            datetime(2027, 12, 24, 8, 30, 0, tzinfo=BJ),
        ]
        self.assertEqual(fires, expected)

    def test_job_wrapper_is_synchronous_and_calls_if_open(self):
        import inspect
        with patch.object(logging.config, "fileConfig"):
            if "main" in sys.modules:
                main_mod = sys.modules["main"]
            else:
                import main as main_mod

        self.assertFalse(inspect.iscoroutinefunction(main_mod.job_precompute_yearly_stats_scheduled))
        with patch.object(main_mod, "precompute_yearly_stats_if_open", return_value=7) as mock_fn:
            self.assertEqual(main_mod.job_precompute_yearly_stats_scheduled(workers=2), 7)
            mock_fn.assert_called_once_with(workers=2)


if __name__ == "__main__":
    unittest.main()
