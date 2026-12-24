import asyncio
import copy
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

# Ensure dummy env vars exist before importing config/Mongodb
os.environ.setdefault("OSU_CLIENT_ID", "test_client")
os.environ.setdefault("OSU_CLIENT_SECRET", "test_secret")
os.environ.setdefault("MONGO_URI", "mongodb://localhost:27017/atri_unit_test_unused")
os.environ.setdefault("OSU_OAUTH_REDIRECT_URI", "https://example.com/oauth/osu/callback")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, key_or_list, direction=1):
        if isinstance(key_or_list, list):
            for field, d in reversed(key_or_list):
                self._docs.sort(key=lambda x: x.get(field) if x.get(field) is not None else "", reverse=(d == -1))
        else:
            self._docs.sort(
                key=lambda x: x.get(key_or_list) if x.get(key_or_list) is not None else "",
                reverse=(direction == -1),
            )
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    def __iter__(self):
        return iter(copy.deepcopy(self._docs))


class FakeResult:
    def __init__(self, matched_count=0, modified_count=0):
        self.matched_count = matched_count
        self.modified_count = modified_count


def _match(doc, query):
    if not query:
        return True
    for k, v in query.items():
        if k == "$or":
            if not any(_match(doc, sub) for sub in v):
                return False
            continue
        dv = doc.get(k)
        if isinstance(v, dict):
            if "$in" in v and dv not in v["$in"]:
                return False
            if "$nin" in v and dv in v["$nin"]:
                return False
            if "$lt" in v and not (dv is not None and dv < v["$lt"]):
                return False
            if "$regex" in v:
                import re as _re
                flags = _re.IGNORECASE if "i" in str(v.get("$options") or "") else 0
                if not isinstance(dv, str) or _re.search(v["$regex"], dv, flags) is None:
                    return False
        else:
            if dv != v:
                return False
    return True


def _apply_update(doc, update):
    if "$set" in update:
        for k, v in update["$set"].items():
            doc[k] = copy.deepcopy(v)
    if "$setOnInsert" in update:
        for k, v in update["$setOnInsert"].items():
            if k not in doc:
                doc[k] = copy.deepcopy(v)


class FakeCollection:
    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        from pymongo.errors import DuplicateKeyError

        if "_id" in doc and any(d.get("_id") == doc["_id"] for d in self.docs):
            raise DuplicateKeyError("duplicate _id")
        self.docs.append(copy.deepcopy(doc))

    def find_one(self, query, projection=None):
        for d in self.docs:
            if _match(d, query):
                return copy.deepcopy(d)
        return None

    def find(self, query=None, projection=None):
        return FakeCursor([d for d in self.docs if _match(d, query or {})])

    def count_documents(self, query=None):
        return sum(1 for d in self.docs if _match(d, query or {}))

    def update_one(self, query, update, upsert=False):
        for d in self.docs:
            if _match(d, query):
                _apply_update(d, update)
                return FakeResult(1, 1)
        if upsert:
            new_doc = {k: v for k, v in query.items() if not isinstance(v, dict)}
            _apply_update(new_doc, update)
            self.docs.append(new_doc)
            return FakeResult(0, 1)
        return FakeResult(0, 0)

    def update_many(self, query, update):
        matched = 0
        for d in self.docs:
            if _match(d, query):
                _apply_update(d, update)
                matched += 1
        return FakeResult(matched, matched)

    def delete_one(self, query):
        for i, d in enumerate(self.docs):
            if _match(d, query):
                self.docs.pop(i)
                return FakeResult(1, 1)
        return FakeResult(0, 0)

    def delete_many(self, query):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _match(d, query)]
        removed = before - len(self.docs)
        return FakeResult(removed, removed)

    def find_one_and_delete(self, query, sort=None):
        matches = [d for d in self.docs if _match(d, query)]
        if not matches:
            return None
        if sort:
            for field, direction in reversed(sort):
                matches.sort(
                    key=lambda x: x.get(field) if x.get(field) is not None else "",
                    reverse=(direction == -1),
                )
        chosen = matches[0]
        self.docs.remove(chosen)
        return copy.deepcopy(chosen)

    def bulk_write(self, ops):
        for op in ops:
            self.update_one(op._filter, op._doc, upsert=op._upsert)


class FakeDB:
    def __init__(self):
        self.collection = FakeCollection()

    def find_one(self, query):
        return self.collection.find_one(query)

    def find(self, query):
        return self.collection.find(query)

    def update(self, query, data, upsert=True):
        self.collection.update_one(query, data, upsert=upsert)

    def insert(self, data):
        self.collection.insert_one(data)

    def delete(self, query):
        self.collection.delete_one(query)

    def bulk_write(self, ops):
        self.collection.bulk_write(ops)


def _make_bp1(score_id, user_id, pp=650.0, ended_at=None, has_replay=True):
    if ended_at is None:
        ended_at = datetime.now().astimezone().isoformat()
    return {
        "id": score_id,
        "user_id": user_id,
        "pp": pp,
        "accuracy": 0.985,
        "max_combo": 1200,
        "rank": "S",
        "mods": [{"acronym": "HD"}, {"acronym": "DT"}],
        "statistics": {"great": 900, "ok": 10, "meh": 0, "miss": 2, "slider_break": 1},
        "has_replay": has_replay,
        "ended_at": ended_at,
        "build_id": 12345,
        "user": {"id": user_id, "username": f"Player{user_id}", "country_code": "CN"},
        "beatmap": {
            "id": 999,
            "beatmapset_id": 888,
            "version": "Insane",
            "difficulty_rating": 7.5,
            "cs": 4.0,
            "ar": 9.5,
            "accuracy": 9.0,
            "drain": 5.5,
            "bpm": 200.0,
            "total_length": 150,
            "max_combo": 1300,
            "status": "ranked",
            "checksum": "abc123",
        },
        "beatmapset": {
            "id": 888,
            "title": "Test Song",
            "artist": "Test Artist",
            "creator": "Mapper",
            "covers": {"cover@2x": "https://example.com/cover.jpg"},
        },
    }


class TestRenderPipeline(unittest.TestCase):
    def setUp(self):
        self.db_user = FakeDB()
        self.db_bind = FakeDB()
        self.db_bp = FakeDB()
        self.db_score = FakeDB()
        self.db_cn1000 = FakeDB()
        self.db_pending = FakeDB()
        self.db_rendering = FakeDB()
        self.db_done = FakeDB()
        self.db_skip = FakeDB()
        self.db_watermark = FakeDB()
        self.db_oauth_state = FakeDB()
        self.db_daily_issues = FakeDB()

        import ATRIlib.DB.Mongodb as mongo_mod
        import ATRIlib.Manager.CN1000Manager as cn_mod
        import ATRIlib.Manager.OAuthManager as oauth_mod
        import ATRIlib.Manager.RenderQueueManager as rq_mod
        import ATRIlib.Manager.UserManager as um_mod

        self.patchers = [
            patch.object(mongo_mod, "db_user", self.db_user),
            patch.object(mongo_mod, "db_bind", self.db_bind),
            patch.object(mongo_mod, "db_bp", self.db_bp),
            patch.object(mongo_mod, "db_score", self.db_score),
            patch.object(mongo_mod, "db_cn1000", self.db_cn1000),
            patch.object(mongo_mod, "db_render_pending", self.db_pending),
            patch.object(mongo_mod, "db_render_rendering", self.db_rendering),
            patch.object(mongo_mod, "db_render_done", self.db_done),
            patch.object(mongo_mod, "db_render_skip", self.db_skip),
            patch.object(mongo_mod, "db_render_watermark", self.db_watermark),
            patch.object(mongo_mod, "db_oauth_state", self.db_oauth_state),
            patch.object(mongo_mod, "db_render_daily_issues", self.db_daily_issues),
            patch.object(cn_mod, "db_cn1000", self.db_cn1000),
            patch.object(cn_mod, "db_bp", self.db_bp),
            patch.object(cn_mod, "db_render_watermark", self.db_watermark),
            patch.object(oauth_mod, "db_bind", self.db_bind),
            patch.object(oauth_mod, "db_oauth_state", self.db_oauth_state),
            patch.object(rq_mod, "db_cn1000", self.db_cn1000),
            patch.object(rq_mod, "db_bind", self.db_bind),
            patch.object(rq_mod, "db_user", self.db_user),
            patch.object(rq_mod, "db_render_pending", self.db_pending),
            patch.object(rq_mod, "db_render_rendering", self.db_rendering),
            patch.object(rq_mod, "db_render_done", self.db_done),
            patch.object(rq_mod, "db_render_skip", self.db_skip),
            patch.object(rq_mod, "db_render_watermark", self.db_watermark),
            patch.object(rq_mod, "db_render_daily_issues", self.db_daily_issues),
            patch.object(rq_mod, "db_bp", self.db_bp),
            patch.object(rq_mod, "db_score", self.db_score),
            patch.object(um_mod, "db_bp", self.db_bp),
            patch.object(um_mod, "db_score", self.db_score),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()

    def test_timestamps_and_bind_verify_reset(self):
        import ATRIlib.DB.Mongodb as mongo_mod

        raw_user = {"id": 1001, "username": "Alice"}
        mongo_mod.update_db_user(raw_user)
        self.assertNotIn("updated_at", raw_user)
        u_doc = self.db_user.find_one({"id": 1001})
        self.assertTrue(u_doc["updated_at"].endswith("Z"))
        self.assertEqual(len(u_doc["updated_at"]), 20)
        self.assertNotIn("updated_date", u_doc)

        # seed cn1000 entry to confirm update_db_bp only writes unified bp.updated_at
        self.db_cn1000.collection.insert_one({"user_id": 1001, "active": True, "country_rank": 10})
        raw_bp = {"bps": [1]}
        mongo_mod.update_db_bp(1001, raw_bp)
        self.assertNotIn("updated_at", raw_bp)
        bp_doc = self.db_bp.find_one({"id": 1001})
        cn_doc = self.db_cn1000.find_one({"user_id": 1001})
        self.assertTrue(bp_doc["updated_at"].endswith("Z"))
        self.assertNotIn("updated_date", bp_doc)
        self.assertNotIn("bp_updated_at", cn_doc)
        self.assertNotIn("bp_updated_date", cn_doc)

        # bind verify preserved on same user_id, reset on different user_id
        mongo_mod.update_db_bind(123456, {"id": 1001}, verify=True, verified_osu_id=1001)
        b_doc = self.db_bind.find_one({"id": 123456})
        self.assertTrue(b_doc["verify"])
        self.assertTrue(b_doc["updated_at"].endswith("Z"))
        self.assertNotIn("verified_at", b_doc)
        mongo_mod.update_db_bind(123456, {"id": 1001})
        self.assertTrue(self.db_bind.find_one({"id": 123456})["verify"])
        mongo_mod.update_db_bind(123456, {"id": 2002})
        self.assertFalse(self.db_bind.find_one({"id": 123456})["verify"])
        self.assertIsNone(self.db_bind.find_one({"id": 123456})["verified_osu_id"])

    def test_sync_cn1000_full_and_boundary_plus_remaining_skip(self):
        import ATRIlib.Manager.CN1000Manager as cn_mod
        import ATRIlib.DB.Mongodb as mongo_mod

        async def fake_fetch(page):
            base = (page - 1) * 50
            return {
                "ranking": [
                    {
                        "global_rank": base + i + 1,
                        "pp": 15000.0 - (base + i) * 5.0,
                        "user": {"id": base + i + 1, "username": f"U{base+i+1}", "country_code": "CN"},
                    }
                    for i in range(50)
                ]
            }

        summary_full = asyncio.run(cn_mod.sync_cn1000(full_refresh=False, fetch_page_fn=fake_fetch))
        self.assertEqual(summary_full["mode"], "full")
        self.assertEqual(summary_full["active_total"], 1000)
        self.assertEqual(summary_full["cn1000_pp"], 15000.0 - 999 * 5.0)

        # Mark user 10 as already BP-updated today (simulating bind-first stage)
        mongo_mod.update_db_bp(10, {"bps": [10]})
        remaining = cn_mod.get_remaining_cn1000_user_ids_for_bp()
        self.assertEqual(len(remaining), 999)
        self.assertNotIn(10, remaining)

        # Boundary refresh promotes 1050 into rank 1000 and drops 1000 to rank 1001
        async def fake_boundary(page):
            if page == 20:
                rows = [
                    {"global_rank": 950 + i + 1, "pp": 10000.0 - i, "user": {"id": 950 + i + 1, "username": f"U{950+i+1}"}}
                    for i in range(49)
                ]
                rows.append({"global_rank": 1000, "pp": 9001.0, "user": {"id": 1050, "username": "NewTop1000"}})
                return {"ranking": rows}
            if page == 21:
                return {"ranking": [{"global_rank": 1001, "pp": 9000.0, "user": {"id": 1000, "username": "Dropped"}}]}
            return {"ranking": []}

        summary_b = asyncio.run(cn_mod.sync_cn1000(full_refresh=False, fetch_page_fn=fake_boundary))
        self.assertEqual(summary_b["mode"], "boundary")
        self.assertTrue(self.db_cn1000.find_one({"user_id": 1050})["active"])
        self.assertFalse(self.db_cn1000.find_one({"user_id": 1000})["active"])
        wm_doc = self.db_watermark.find_one({"_id": "global"})
        self.assertEqual(wm_doc["cn1000_pp"], 9001.0)
        self.assertTrue(wm_doc["updated_at"].endswith("Z"))
        self.assertNotIn("cn1000_rank_updated_at", wm_doc)
        # Strict unified timestamp field: only updated_at on cn1000
        cn10 = self.db_cn1000.find_one({"user_id": 10})
        self.assertTrue(cn10["updated_at"].endswith("Z"))
        for bad_key in ("bp_updated_at", "bp_updated_date", "rank_updated_at", "rank_updated_date", "dropped_at"):
            self.assertNotIn(bad_key, cn10)

    def test_enqueue_date_watermark_dedup_and_state_transitions(self):
        import ATRIlib.Manager.RenderQueueManager as rq_mod
        from ATRIlib.DB.Mongodb import BEIJING_TZ, beijing_today_str, format_api_utc, utc_now

        now_utc = utc_now()
        now_bj = now_utc.astimezone(BEIJING_TZ)
        today_str = beijing_today_str()
        rq_mod.update_watermark({"watermark_date": today_str})
        # Set CN#1000 total PP threshold to 8000; user 2 (verified non-CN#1000) has 8500pp (> 8000)
        self.db_watermark.collection.update_one(
            {"_id": "global"},
            {"$set": {"cn1000_pp": 8000.0, "watermark_date": today_str}},
            upsert=True,
        )
        # user 1 in cn1000, user 2 verified only (8500pp), user 3 neither, user 4 verified only (7500pp <= 8000)
        self.db_cn1000.collection.insert_one({"user_id": 1, "active": True, "country_rank": 5})
        self.db_bind.collection.insert_one({"id": 777, "user_id": 2, "verify": True})
        self.db_user.collection.insert_one({"id": 2, "username": "VerifiedHigh", "statistics": {"pp": 8500.0}})
        self.db_bind.collection.insert_one({"id": 778, "user_id": 4, "verify": True})
        self.db_user.collection.insert_one({"id": 4, "username": "VerifiedLow", "statistics": {"pp": 7500.0}})

        # Uneligible unverified user ignored
        r = rq_mod.check_and_enqueue_bp1(_make_bp1(101, 3), now_bj=now_bj)
        self.assertEqual(r["action"], "ignored")
        self.assertEqual(r["reason"], "need_verify")

        # Verified non-CN#1000 with total PP <= CN#1000 threshold rejected
        r_low = rq_mod.check_and_enqueue_bp1(_make_bp1(110, 4), now_bj=now_bj)
        self.assertEqual(r_low["action"], "ignored")
        self.assertEqual(r_low["reason"], "below_cn1000_total_pp")

        # Below watermark_date ignored
        old_time = format_api_utc(now_utc - timedelta(days=2))
        r = rq_mod.check_and_enqueue_bp1(_make_bp1(102, 1, ended_at=old_time), now_bj=now_bj)
        self.assertEqual(r["reason"], "below_watermark_date")

        # has_replay=False goes to render_skip
        r = rq_mod.check_and_enqueue_bp1(_make_bp1(103, 1, has_replay=False), now_bj=now_bj)
        self.assertEqual(r["action"], "skipped")
        self.assertIsNotNone(self.db_skip.find_one({"_id": 103}))

        # Valid cn1000 & verified go to render_pending
        self.assertEqual(rq_mod.check_and_enqueue_bp1(_make_bp1(104, 1, pp=700.0), now_bj=now_bj)["action"], "enqueued")
        self.assertEqual(rq_mod.check_and_enqueue_bp1(_make_bp1(105, 2, pp=400.0), now_bj=now_bj)["action"], "enqueued")
        # Duplicate rejected
        self.assertEqual(rq_mod.check_and_enqueue_bp1(_make_bp1(104, 1), now_bj=now_bj)["reason"], "duplicate:render_pending")

        # Verified user has higher priority (2 > 1) so claimed first
        rq_mod.update_watermark({"max_rendering": 1, "max_attempts": 2})
        task, reason = rq_mod.claim_render_task("gpu-1")
        self.assertEqual(reason, "claimed")
        self.assertEqual(task["_id"], 105)
        self.assertTrue(task["updated_at"].endswith("Z"))
        self.assertTrue(task["lease_until"].endswith("Z"))
        self.assertNotIn("claimed_at", task)

        # max_rendering enforced
        task2, reason2 = rq_mod.claim_render_task("gpu-2")
        self.assertIsNone(task2)
        self.assertEqual(reason2, "max_rendering_reached")

        # Complete moves rendering -> done
        done = rq_mod.complete_render_task(105, {"bvid": "BV1TEST000001"})
        self.assertEqual(done["bvid"], "BV1TEST000001")
        self.assertTrue(done["updated_at"].endswith("Z"))
        self.assertNotIn("completed_at", done)
        self.assertNotIn("claimed_at", done)
        self.assertIsNone(self.db_rendering.find_one({"_id": 105}))
        self.assertIsNotNone(self.db_done.find_one({"_id": 105}))

        # Reclaim expired lease -> retries once then moves to skip
        task3, _ = rq_mod.claim_render_task("gpu-1")
        self.assertEqual(task3["_id"], 104)
        past = format_api_utc(now_utc - timedelta(minutes=5))
        self.db_rendering.collection.update_one({"_id": 104}, {"$set": {"lease_until": past}})
        res1 = rq_mod.reclaim_expired_render_tasks()
        self.assertEqual(res1["requeued"], 1)
        task4, _ = rq_mod.claim_render_task("gpu-1")
        self.assertEqual(task4["attempts"], 2)
        self.db_rendering.collection.update_one({"_id": 104}, {"$set": {"lease_until": past}})
        res2 = rq_mod.reclaim_expired_render_tasks()
        self.assertEqual(res2["skipped"], 1)
        skip104 = self.db_skip.find_one({"_id": 104})
        self.assertIsNotNone(skip104)
        self.assertNotIn("skipped_at", skip104)
        self.assertNotIn("claimed_at", skip104)

        # Advance watermark_date rejects scores dated before tomorrow
        tomorrow_str = (now_bj + timedelta(days=1)).strftime("%Y-%m-%d")
        wm = rq_mod.advance_watermark_date(tomorrow_str)
        self.assertEqual(wm["watermark_date"], tomorrow_str)
        res_old = rq_mod.check_and_enqueue_bp1(_make_bp1(106, 1, ended_at=format_api_utc(now_utc)), now_bj=now_bj)
        self.assertEqual(res_old["reason"], "below_watermark_date")

        # CL mod must never be written into render queue docs, and mods follow reading order
        self.assertEqual(
            rq_mod._normalize_mods([{"acronym": "CL"}, {"acronym": "DT"}, {"acronym": "HD"}]),
            ["HD", "DT"],
        )
        self.assertEqual(
            rq_mod._normalize_mods(["HR", "DT", "HD"]),
            ["HD", "DT", "HR"],
        )
        bp1_cl = _make_bp1(111, 1, pp=680.0, ended_at=format_api_utc(now_utc + timedelta(days=1)))
        bp1_cl["mods"] = [{"acronym": "CL"}, {"acronym": "DT"}, {"acronym": "HD"}]
        self.assertEqual(rq_mod.check_and_enqueue_bp1(bp1_cl, now_bj=now_bj)["action"], "enqueued")
        self.assertEqual(self.db_pending.find_one({"_id": 111})["mods"], ["HD", "DT"])

        # Default advance_watermark_date advances monotonically to yesterday (UTC+8)
        rq_mod.update_watermark({"watermark_date": "2026-12-01"})
        expected_yesterday = (rq_mod.utc_now().astimezone(rq_mod.BEIJING_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
        wm_default = rq_mod.advance_watermark_date()
        self.assertEqual(wm_default["watermark_date"], expected_yesterday)

        # UTC -> UTC+8 date rollover check (DB keeps raw API ended_at, no *_bj fields!)
        rq_mod.update_watermark({"watermark_date": "2026-12-20"})
        res_utc_ok = rq_mod.check_and_enqueue_bp1(_make_bp1(107, 1, ended_at="2026-12-19T18:00:00Z"))
        self.assertEqual(res_utc_ok["action"], "enqueued")
        doc107 = self.db_pending.find_one({"_id": 107})
        self.assertEqual(doc107["ended_at"], "2026-12-19T18:00:00Z")
        self.assertTrue(doc107["created_at"].endswith("Z"))
        self.assertTrue(doc107["updated_at"].endswith("Z"))
        self.assertNotIn("ended_at_bj", doc107)
        self.assertNotIn("ended_date_bj", doc107)

        res_naive_utc_ok = rq_mod.check_and_enqueue_bp1(_make_bp1(108, 1, ended_at="2026-12-19T18:00:00"))
        self.assertEqual(res_naive_utc_ok["action"], "enqueued")
        doc108 = self.db_pending.find_one({"_id": 108})
        self.assertEqual(doc108["ended_at"], "2026-12-19T18:00:00")
        self.assertNotIn("ended_at_bj", doc108)

        res_utc_prev = rq_mod.check_and_enqueue_bp1(_make_bp1(109, 1, ended_at="2026-12-19T15:59:59Z"))
        self.assertEqual(res_utc_prev["reason"], "below_watermark_date")

    def test_manual_check_user_bp1_and_wake_push(self):
        import ATRIlib.Manager.RenderQueueManager as rq_mod
        import ATRIlib.Manager.OAuthManager as oauth_mod
        from ATRIlib.DB.Mongodb import beijing_today_str, utc_now_iso

        now_iso = utc_now_iso()
        today_str = beijing_today_str()
        self.db_watermark.collection.update_one(
            {"_id": "global"},
            {"$set": {"cn1000_pp": 8000.0, "watermark_date": today_str}},
            upsert=True,
        )

        # 1) Unbound QQ -> prompts !getbind
        r1 = asyncio.run(rq_mod.manual_check_user_bp1(999999))
        self.assertEqual(r1["status"], "not_bound")
        self.assertIn("!getbind", r1["message"])

        # 2) Bound non-CN#1000 unverified -> prompts !verify without creating OAuth link
        self.db_bind.collection.insert_one({"id": 10001, "user_id": 20001, "verify": False})
        with patch.object(
            oauth_mod,
            "create_osu_oauth_login",
            return_value={"auth_url": "https://osu.ppy.sh/oauth/authorize?test=1"},
        ) as mock_oauth:
            r2 = asyncio.run(rq_mod.manual_check_user_bp1(10001))
        self.assertEqual(r2["status"], "need_verify")
        self.assertIn("!verify", r2["message"])
        self.assertNotIn("oauth/authorize", r2["message"])
        mock_oauth.assert_not_called()

        # 3) Verified non-CN#1000 but total PP <= CN#1000 (7900 <= 8000) -> rejected
        self.db_bind.collection.update_one({"id": 10001}, {"$set": {"verify": True}})

        async def fetch_user_low(uid):
            return {"id": uid, "username": "LowPP", "statistics": {"pp": 7900.0}}

        r3 = asyncio.run(rq_mod.manual_check_user_bp1(10001, fetch_user_fn=fetch_user_low))
        self.assertEqual(r3["status"], "below_cn1000_total_pp")
        self.assertIn("7900.00pp", r3["message"])

        # 4) Verified non-CN#1000 and total PP > CN#1000 (8600 > 8000) -> enqueues & fires wake push
        async def fetch_user_high(uid):
            return {"id": uid, "username": "HighPP", "statistics": {"pp": 8600.0}}

        async def fetch_bps(uid):
            return [_make_bp1(5001, uid, pp=600.0, ended_at=now_iso, has_replay=True)]

        with patch.object(rq_mod, "notify_studios_wake") as mock_wake:
            r4 = asyncio.run(
                rq_mod.manual_check_user_bp1(10001, fetch_bps_fn=fetch_bps, fetch_user_fn=fetch_user_high)
            )
            self.assertEqual(r4["status"], "enqueued")
            mock_wake.assert_called_once_with(5001)

        # 5) Already done -> returns Bilibili link
        rq_mod.claim_render_task("local")
        rq_mod.complete_render_task(5001, {"bvid": "BV1MANUAL0001", "video_url": "https://www.bilibili.com/video/BV1MANUAL0001"})
        r5 = asyncio.run(
            rq_mod.manual_check_user_bp1(10001, fetch_bps_fn=fetch_bps, fetch_user_fn=fetch_user_high)
        )
        self.assertEqual(r5["status"], "already_done")
        self.assertIn("BV1MANUAL0001", r5["message"])

        # 6) Empty CN#1000 PP fails directly in both eligibility/enqueue and sync_cn1000
        import ATRIlib.Manager.CN1000Manager as cn_mod

        self.db_watermark.collection.update_one({"_id": "global"}, {"$set": {"cn1000_pp": 0.0}})
        r_empty_enq = rq_mod.check_and_enqueue_bp1(_make_bp1(5002, 20001, pp=600.0, ended_at=now_iso), user_total_pp=9000.0)
        self.assertEqual(r_empty_enq["action"], "failed")
        self.assertEqual(r_empty_enq["reason"], "cn1000_pp_empty")
        r_empty_manual = asyncio.run(rq_mod.manual_check_user_bp1(10001, fetch_user_fn=fetch_user_high))
        self.assertFalse(r_empty_manual["ok"])
        self.assertEqual(r_empty_manual["status"], "cn1000_pp_empty")

        async def empty_page(page):
            return {"ranking": []}

        with self.assertRaises(RuntimeError):
            asyncio.run(cn_mod.sync_cn1000(full_refresh=True, fetch_page_fn=empty_page))

    def test_oauth_login_and_callback(self):
        import ATRIlib.Manager.OAuthManager as oauth_mod

        # Unbound QQ cannot generate an OAuth login link
        with self.assertRaises(ValueError):
            oauth_mod.create_osu_oauth_login(
                qq_id=88888,
                redirect_uri="https://example.com/oauth/osu/callback",
                authorize_url_fn=lambda state, client_id, redirect_uri, scope: f"https://osu.ppy.sh/oauth/authorize?state={state}",
            )

        # Pre-bind QQ 88888 -> osu! uid 55555 (unverified)
        self.db_bind.collection.insert_one({"id": 88888, "user_id": 55555, "verify": False})

        login_old = oauth_mod.create_osu_oauth_login(
            qq_id=88888,
            redirect_uri="https://example.com/oauth/osu/callback",
            authorize_url_fn=lambda state, client_id, redirect_uri, scope: f"https://osu.ppy.sh/oauth/authorize?state={state}",
        )
        self.assertIn(login_old["state"], login_old["auth_url"])

        # Generating a new link invalidates the prior unused state for this QQ
        login = oauth_mod.create_osu_oauth_login(
            qq_id=88888,
            redirect_uri="https://example.com/oauth/osu/callback",
            authorize_url_fn=lambda state, client_id, redirect_uri, scope: f"https://osu.ppy.sh/oauth/authorize?state={state}",
        )
        self.assertIsNone(self.db_oauth_state.find_one({"_id": login_old["state"]}))
        self.assertEqual(self.db_oauth_state.find_one({"_id": login["state"]})["expected_osu_id"], 55555)

        async def fake_exchange(**kwargs):
            return {"access_token": "tok_abc"}

        async def fake_me_wrong(token):
            self.assertEqual(token, "tok_abc")
            return {"id": 99999, "username": "OtherPlayer"}

        async def fake_me(token):
            self.assertEqual(token, "tok_abc")
            return {"id": 55555, "username": "VerifiedPlayer"}

        import sys as _sys
        import types as _types

        fake_bind = _types.ModuleType("ATRIlib.bind")
        fake_bind.is_blacklisted = lambda uid: False

        # Mismatched osu! account must fail and leave bind untouched
        with patch.dict(_sys.modules, {"ATRIlib.bind": fake_bind}):
            with self.assertRaises(ValueError):
                asyncio.run(
                    oauth_mod.handle_osu_oauth_callback(
                        code="code_wrong",
                        state=login["state"],
                        exchange_fn=fake_exchange,
                        me_fn=fake_me_wrong,
                    )
                )
        bind_after_wrong = self.db_bind.find_one({"id": 88888})
        self.assertFalse(bind_after_wrong["verify"])
        self.assertEqual(bind_after_wrong["user_id"], 55555)

        # Prior invalidated state must fail
        with patch.dict(_sys.modules, {"ATRIlib.bind": fake_bind}):
            with self.assertRaises(ValueError):
                asyncio.run(
                    oauth_mod.handle_osu_oauth_callback(
                        code="code_old",
                        state=login_old["state"],
                        exchange_fn=fake_exchange,
                        me_fn=fake_me,
                    )
                )

        # Fresh link with matching osu! account succeeds
        login_ok = oauth_mod.create_osu_oauth_login(
            qq_id=88888,
            redirect_uri="https://example.com/oauth/osu/callback",
            authorize_url_fn=lambda state, client_id, redirect_uri, scope: f"https://osu.ppy.sh/oauth/authorize?state={state}",
        )
        with patch.dict(_sys.modules, {"ATRIlib.bind": fake_bind}):
            res = asyncio.run(
                oauth_mod.handle_osu_oauth_callback(
                    code="code123",
                    state=login_ok["state"],
                    exchange_fn=fake_exchange,
                    me_fn=fake_me,
                )
            )
        self.assertTrue(res["verify"])
        self.assertTrue(self.db_bind.find_one({"id": 88888})["verify"])

        # Reusing consumed state fails
        with self.assertRaises(ValueError):
            asyncio.run(
                oauth_mod.handle_osu_oauth_callback(
                    code="code123",
                    state=login_ok["state"],
                    exchange_fn=fake_exchange,
                    me_fn=fake_me,
                )
            )

    def test_oauth_public_app_isolation(self):
        from fastapi.testclient import TestClient
        from ATRIlib.oauth_public import build_oauth_public_app

        client = TestClient(build_oauth_public_app())
        health = client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"ok": True, "service": "atri-oauth-callback"})

        cb = client.get("/oauth/osu/callback")
        self.assertEqual(cb.status_code, 400)
        self.assertTrue(cb.headers.get("content-type", "").startswith("text/html"))
        self.assertEqual(cb.headers.get("cache-control"), "no-store")
        self.assertIn("<h2>认证失败</h2>", cb.text)
        self.assertNotIn("code", cb.text)
        self.assertNotIn("state", cb.text)

        for path in ("/docs", "/redoc", "/openapi.json", "/oauth/osu/login?qq_id=1", "/render/status", "/qq/avgpp"):
            self.assertEqual(client.get(path).status_code, 404, f"{path} should be 404 on isolated oauth app")

    def test_lookup_score_for_render(self):
        import sys as _sys
        import types as _types
        from unittest.mock import AsyncMock
        import ATRIlib.Manager.RenderQueueManager as rq_mod

        class FakeScoreNotFound(Exception):
            pass

        fake_ppy = _types.ModuleType("ATRIlib.API.PPYapiv2")
        fake_ppy.ScoreNotFound = FakeScoreNotFound
        fake_ppy.get_score_by_id = AsyncMock()
        fake_ppy.get_beatmap_info = AsyncMock()
        fake_ppy.get_user_info_fromid = AsyncMock()

        import ATRIlib.API as api_pkg
        with patch.dict(_sys.modules, {"ATRIlib.API.PPYapiv2": fake_ppy}), \
             patch.object(api_pkg, "PPYapiv2", fake_ppy, create=True):
            # 1. Hit render_skip directly (zero API calls)
            self.db_skip.collection.insert_one({"_id": 8111520881, "score_id": 8111520881, "username": "Ikuta Haruki"})
            doc, src = asyncio.run(rq_mod.lookup_score_for_render(8111520881))
            self.assertEqual(src, "db:render_skip")
            self.assertEqual(doc["username"], "Ikuta Haruki")
            self.assertEqual(fake_ppy.get_score_by_id.call_count, 0)

            # 2. Hit db_score, enrich user + beatmap, strip CL mod
            self.db_user.collection.insert_one({"id": 4242, "username": "LocalUser", "avatar_url": "https://a.ppy.sh/4242"})
            self.db_score.collection.insert_one({
                "id": 222333,
                "user_id": 4242,
                "beatmap_id": 999888,
                "pp": 321.5,
                "accuracy": 0.985,
                "max_combo": 450,
                "rank": "S",
                "mods": [{"acronym": "HD"}, {"acronym": "CL"}],
                "statistics": {"great": 300, "ok": 5, "meh": 0, "miss": 0},
                "ended_at": "2026-12-20T05:00:00Z",
                "has_replay": True,
            })
            fake_bm = {
                "id": 999888,
                "beatmapset_id": 777666,
                "version": "Extra",
                "difficulty_rating": 6.1,
                "status": "ranked",
                "beatmapset": {
                    "id": 777666,
                    "title": "Test Song",
                    "artist": "Test Artist",
                    "creator": "Mapper",
                    "covers": {"cover@2x": "https://example.com/c.jpg"},
                },
            }
            fake_ppy.get_beatmap_info = AsyncMock(return_value=fake_bm)
            doc2, src2 = asyncio.run(rq_mod.lookup_score_for_render(222333))
            self.assertEqual(src2, "db:score")
            self.assertEqual(doc2["username"], "LocalUser")
            self.assertEqual(doc2["title"], "Test Song")
            self.assertEqual(doc2["mods"], ["HD"])

            # 3. Fallback to osu! API v2; 404 returns (None, "not_found")
            api_score = {
                "id": 444555,
                "user_id": 888,
                "user": {"id": 888, "username": "ApiUser", "country_code": "CN"},
                "beatmap_id": 111222,
                "beatmap": {"id": 111222, "beatmapset_id": 333444, "version": "Insane", "difficulty_rating": 5.5},
                "beatmapset": {"id": 333444, "title": "Api Song", "artist": "Api Artist", "creator": "Creator"},
                "pp": 512.0,
                "accuracy": 0.991,
                "max_combo": 600,
                "rank": "SH",
                "mods": [{"acronym": "HD"}, {"acronym": "DT"}, {"acronym": "CL"}],
                "statistics": {"great": 400, "ok": 3, "meh": 0, "miss": 0},
                "ended_at": "2026-12-20T06:00:00Z",
                "has_replay": True,
            }
            fake_ppy.get_score_by_id = AsyncMock(return_value=api_score)
            doc3, src3 = asyncio.run(rq_mod.lookup_score_for_render(444555))
            self.assertEqual(src3, "osu_api")
            self.assertEqual(doc3["username"], "ApiUser")
            self.assertEqual(doc3["mods"], ["HD", "DT"])

            fake_ppy.get_score_by_id = AsyncMock(side_effect=FakeScoreNotFound(999999))
            doc4, src4 = asyncio.run(rq_mod.lookup_score_for_render(999999))
            self.assertIsNone(doc4)
            self.assertEqual(src4, "not_found")

    def test_rescan_cached_bp1_for_watermark(self):
        import sys as _sys
        import types as _types
        from unittest.mock import AsyncMock
        import ATRIlib.Manager.RenderQueueManager as rq_mod

        rq_mod.update_watermark({"watermark_date": "2026-12-20", "cn1000_pp": 6000.0})
        self.db_cn1000.collection.insert_one({"user_id": 101, "username": "P1", "active": True, "pp": 8000.0})
        self.db_cn1000.collection.insert_one({"user_id": 102, "username": "P2", "active": True, "pp": 7500.0})
        self.db_cn1000.collection.insert_one({"user_id": 103, "username": "P3", "active": True, "pp": 7000.0})
        self.db_user.collection.insert_one({"id": 101, "username": "P1"})
        self.db_user.collection.insert_one({"id": 102, "username": "P2"})
        self.db_user.collection.insert_one({"id": 103, "username": "P3"})

        # P1: replay=True on 2026-12-19 -> enqueue
        # P2: replay=False on 2026-12-19 -> skip
        # P3: replay=True on 2026-12-20 but already in render_skip -> duplicate
        self.db_bp.collection.insert_one({"id": 101, "bps": [90001], "bps_createdate": ["2026-12-19T12:00:00Z"]})
        self.db_bp.collection.insert_one({"id": 102, "bps": [90002], "bps_createdate": ["2026-12-19T13:00:00Z"]})
        self.db_bp.collection.insert_one({"id": 103, "bps": [90003], "bps_createdate": ["2026-12-20T01:00:00Z"]})
        self.db_skip.collection.insert_one({"_id": 90003, "score_id": 90003, "skip_reason": "no_replay"})

        self.db_score.collection.insert_one({
            "id": 90001, "user_id": 101, "beatmap_id": 501, "pp": 500.0, "accuracy": 0.99,
            "max_combo": 500, "rank": "S", "mods": ["HD"], "statistics": {"great": 200}, "has_replay": True,
            "ended_at": "2026-12-19T12:00:00Z",
        })
        self.db_score.collection.insert_one({
            "id": 90002, "user_id": 102, "beatmap_id": 501, "pp": 480.0, "accuracy": 0.98,
            "max_combo": 450, "rank": "S", "mods": [], "statistics": {"great": 190}, "has_replay": False,
            "ended_at": "2026-12-19T13:00:00Z",
        })
        fake_ppy = _types.ModuleType("ATRIlib.API.PPYapiv2")
        fake_ppy.ScoreNotFound = Exception
        fake_ppy.get_score_by_id = AsyncMock()
        fake_ppy.get_user_info_fromid = AsyncMock(return_value={})
        fake_ppy.get_beatmap_info = AsyncMock(return_value={
            "id": 501, "beatmapset_id": 601, "version": "Extra", "difficulty_rating": 6.0,
            "beatmapset": {"id": 601, "title": "Song", "artist": "Art", "creator": "Map"},
        })

        import ATRIlib.API as api_pkg
        with patch.dict(_sys.modules, {"ATRIlib.API.PPYapiv2": fake_ppy}), \
             patch.object(api_pkg, "PPYapiv2", fake_ppy, create=True), \
             patch.object(rq_mod, "notify_studios_wake") as mock_wake:
            scan = asyncio.run(rq_mod.rescan_cached_bp1_for_watermark("2026-12-19"))

        self.assertEqual(scan["watermark_date"], "2026-12-19")
        self.assertEqual(scan["matched_bp1"], 3)
        self.assertEqual(scan["enqueued"], 1)
        self.assertEqual(scan["skipped_no_replay"], 1)
        self.assertEqual(scan["duplicates"], 1)
        self.assertEqual(scan["errors"], 0)
        self.assertIsNotNone(self.db_pending.collection.find_one({"_id": 90001}))
        self.assertIsNotNone(self.db_skip.collection.find_one({"_id": 90002}))
        mock_wake.assert_called_once_with(90001)

    def test_verify_unbound_returns_empty_string(self):
        import ast

        src = open(os.path.join(ROOT, "ATRIproxy.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        fn_node = next(
            n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "format_qq_verify"
        )
        ns = {}
        exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "ATRIproxy.py", "exec"), ns)
        res = asyncio.run(ns["format_qq_verify"](9999999999))
        self.assertEqual(res, "")

    def test_manual_check_other_player_bp1(self):
        import ATRIlib.Manager.RenderQueueManager as rq_mod
        import ATRIlib.Manager.OAuthManager as oauth_mod
        from ATRIlib.DB.Mongodb import beijing_today_str, utc_now_iso

        now_iso = utc_now_iso()
        today_str = beijing_today_str()
        self.db_watermark.collection.update_one(
            {"_id": "global"},
            {"$set": {"cn1000_pp": 8000.0, "watermark_date": today_str}},
            upsert=True,
        )

        # 1) Other player in CN#1000 (not bound) -> enqueues directly
        self.db_cn1000.collection.insert_one({"user_id": 60001, "username": "CNTop", "active": True, "country_rank": 10})

        async def fetch_bps(uid):
            return [_make_bp1(70000 + uid, uid, pp=650.0, ended_at=now_iso, has_replay=True)]

        with patch.object(rq_mod, "notify_studios_wake") as mock_wake:
            r1 = asyncio.run(rq_mod.manual_check_user_bp1(123, osuname="cntop", fetch_bps_fn=fetch_bps))
        self.assertEqual(r1["status"], "enqueued")
        mock_wake.assert_called_once_with(130001)

        # 2) Other player NOT in CN#1000 and NOT bound -> target_not_bound prompt, no OAuth link
        self.db_user.collection.insert_one({"id": 60002, "username": "OutsiderUnbound", "statistics": {"pp": 9000.0}})
        with patch.object(oauth_mod, "create_osu_oauth_login") as mock_oauth:
            r2 = asyncio.run(rq_mod.manual_check_user_bp1(123, osuname="OutsiderUnbound"))
        self.assertEqual(r2["status"], "target_not_bound")
        self.assertIn("!getbind", r2["message"])
        self.assertIn("!verify", r2["message"])
        mock_oauth.assert_not_called()

        # 3) Other player NOT in CN#1000, bound but unverified -> need_verify prompt, no OAuth link
        self.db_user.collection.insert_one({"id": 60003, "username": "OutsiderUnverified", "statistics": {"pp": 9000.0}})
        self.db_bind.collection.insert_one({"id": 88803, "user_id": 60003, "verify": False})
        with patch.object(oauth_mod, "create_osu_oauth_login") as mock_oauth:
            r3 = asyncio.run(rq_mod.manual_check_user_bp1(123, osuname="OutsiderUnverified"))
        self.assertEqual(r3["status"], "need_verify")
        self.assertIn("!verify", r3["message"])
        self.assertNotIn("oauth/authorize", r3["message"])
        mock_oauth.assert_not_called()

        # 4) Other player NOT in CN#1000, verified & pp > cn1000_pp -> enqueues
        self.db_user.collection.insert_one({"id": 60004, "username": "OutsiderOK", "statistics": {"pp": 9200.0}})
        self.db_bind.collection.insert_one({"id": 88804, "user_id": 60004, "verify": True})

        async def fetch_user_ok(uid):
            return {"id": uid, "username": "OutsiderOK", "statistics": {"pp": 9200.0}}

        with patch.object(rq_mod, "notify_studios_wake") as mock_wake:
            r4 = asyncio.run(
                rq_mod.manual_check_user_bp1(
                    123, osuname="OutsiderOK", fetch_user_fn=fetch_user_ok, fetch_bps_fn=fetch_bps
                )
            )
        self.assertEqual(r4["status"], "enqueued")
        mock_wake.assert_called_once_with(130004)

        # 5) Unknown player -> user_not_found
        async def fetch_none(_name):
            return None

        r5 = asyncio.run(rq_mod.manual_check_user_bp1(123, osuname="NoSuchPlayer999", fetch_user_by_name_fn=fetch_none))
        self.assertEqual(r5["status"], "user_not_found")

    def test_cn1000_remaining_bp_uses_run_start_cutoff(self):
        # Simulate job starting at 04:02 Beijing time (2026-12-23T20:02:00Z).
        # Player 1 updated at 01:00 Beijing time (17:00Z) -> same day, BEFORE cutoff -> must be included!
        # Player 2 updated at 04:02:00 Beijing time (20:02:00Z, exact same second) -> must be skipped!
        # Player 3 updated at 04:03:00 Beijing time (20:03:00Z) -> AFTER cutoff -> must be skipped!
        # Player 4 has no bp doc -> must be included!
        from datetime import datetime, timezone
        import ATRIlib.Manager.CN1000Manager as cn_mod

        run_started = datetime(2026, 12, 23, 20, 2, 0, 750000, tzinfo=timezone.utc)
        for rank, uid in ((1, 201), (2, 202), (3, 203), (4, 204)):
            self.db_cn1000.collection.insert_one(
                {"user_id": uid, "country_rank": rank, "active": True}
            )
        self.db_bp.collection.insert_one({"id": 201, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_bp.collection.insert_one({"id": 202, "updated_at": "2026-12-23T20:02:00Z"})
        self.db_bp.collection.insert_one({"id": 203, "updated_at": "2026-12-23T20:03:00Z"})

        with patch.object(cn_mod, "db_cn1000", self.db_cn1000), \
             patch.object(cn_mod, "db_bp", self.db_bp):
            remaining = cn_mod.get_remaining_cn1000_user_ids_for_bp(cutoff_utc=run_started)
        self.assertEqual(remaining, [201, 204])

    def test_bind_jobs_use_run_start_cutoff(self):
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock
        import ATRIlib.myjobs as myjobs

        run_started = datetime(2026, 12, 23, 20, 2, 0, 500000, tzinfo=timezone.utc)
        self.db_bind.collection.insert_one({"id": 1, "user_id": 301})
        self.db_bind.collection.insert_one({"id": 2, "user_id": 302})
        self.db_bind.collection.insert_one({"id": 3, "user_id": 303})

        # 301 updated earlier the same Beijing day (01:00 CST) -> must be updated!
        # 302 updated at exact run start second -> skipped!
        # 303 updated after run start -> skipped!
        self.db_bp.collection.insert_one({"id": 301, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_bp.collection.insert_one({"id": 302, "updated_at": "2026-12-23T20:02:00Z"})
        self.db_bp.collection.insert_one({"id": 303, "updated_at": "2026-12-23T20:02:30Z"})
        self.db_user.collection.insert_one({"id": 301, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_user.collection.insert_one({"id": 302, "updated_at": "2026-12-23T20:02:00Z"})
        self.db_user.collection.insert_one({"id": 303, "updated_at": "2026-12-23T20:02:30Z"})

        mock_bps = AsyncMock(return_value="bp_ok")
        mock_info = AsyncMock(return_value="info_ok")
        with patch.object(myjobs, "db_bind", self.db_bind), \
             patch.object(myjobs, "db_bp", self.db_bp), \
             patch.object(myjobs, "db_user", self.db_user), \
             patch.object(myjobs, "multi_update_users_bps_async", mock_bps), \
             patch.object(myjobs, "multi_update_users_info_async", mock_info):
            bp_res = asyncio.run(
                myjobs.job_update_all_bind_user_bps.__wrapped__(cutoff_utc=run_started)
            )
            info_res = asyncio.run(
                myjobs.job_update_all_bind_user_info.__wrapped__(cutoff_utc=run_started)
            )

        mock_bps.assert_awaited_once_with([301])
        mock_info.assert_awaited_once_with([301])
        self.assertIn("跳过本次已更新2个", bp_res)
        self.assertIn("跳过本次已更新2个", info_res)

    def test_latest_beijing_schedule_utc(self):
        from datetime import datetime, timezone
        import ATRIlib.DB.Mongodb as mongo_mod

        # 06:00 CST (2026-12-23T22:00:00Z) -> today 04:02 CST (2026-12-23T20:02:00Z)
        with patch.object(mongo_mod, "utc_now", return_value=datetime(2026, 12, 23, 22, 0, 0, tzinfo=timezone.utc)):
            self.assertEqual(
                mongo_mod.latest_beijing_schedule_utc(4, 2),
                datetime(2026, 12, 23, 20, 2, 0, tzinfo=timezone.utc),
            )
        # 02:00 CST (2026-12-23T18:00:00Z) -> yesterday 04:02 CST (2026-12-22T20:02:00Z)
        with patch.object(mongo_mod, "utc_now", return_value=datetime(2026, 12, 23, 18, 0, 0, tzinfo=timezone.utc)):
            self.assertEqual(
                mongo_mod.latest_beijing_schedule_utc(4, 2),
                datetime(2026, 12, 22, 20, 2, 0, tzinfo=timezone.utc),
            )

    def test_catchup_eligible_bps_retries_only_stale_eligible_users(self):
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock
        import ATRIlib.myjobs as myjobs

        # 04:02 CST = 2026-12-23T20:02:00Z
        cutoff = datetime(2026, 12, 23, 20, 2, 0, tzinfo=timezone.utc)
        self.db_watermark.collection.insert_one({"_id": "global", "cn1000_pp": 8000.0})

        # A (401): CN#1000 updated at 04:05 CST -> skipped
        # B (402): CN#1000 stale (01:00 CST) -> retried!
        self.db_cn1000.collection.insert_one({"user_id": 401, "country_rank": 1, "active": True})
        self.db_cn1000.collection.insert_one({"user_id": 402, "country_rank": 2, "active": True})
        # C (403): non-CN#1000 verify=True, pp=9000 (>8000), stale bp -> retried!
        # D (404): non-CN#1000 verify=True, pp=7000 (<=8000), stale bp -> excluded!
        # E (405): non-CN#1000 verify=False, pp=9500 (>8000), stale bp -> excluded!
        self.db_bind.collection.insert_one({"id": 10, "user_id": 403, "verify": True})
        self.db_bind.collection.insert_one({"id": 11, "user_id": 404, "verify": True})
        self.db_bind.collection.insert_one({"id": 12, "user_id": 405, "verify": False})

        self.db_user.collection.insert_one({"id": 403, "statistics": {"pp": 9000.0}, "updated_at": "2026-12-23T20:03:00Z"})
        self.db_user.collection.insert_one({"id": 404, "statistics": {"pp": 7000.0}, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_user.collection.insert_one({"id": 405, "statistics": {"pp": 9500.0}, "updated_at": "2026-12-23T17:00:00Z"})

        self.db_bp.collection.insert_one({"id": 401, "updated_at": "2026-12-23T20:05:00Z"})
        self.db_bp.collection.insert_one({"id": 402, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_bp.collection.insert_one({"id": 403, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_bp.collection.insert_one({"id": 404, "updated_at": "2026-12-23T17:00:00Z"})
        self.db_bp.collection.insert_one({"id": 405, "updated_at": "2026-12-23T17:00:00Z"})

        mock_bps = AsyncMock(return_value="catchup_ok")
        mock_info = AsyncMock(return_value="info_ok")
        mock_sync = AsyncMock(return_value={})
        with patch.object(myjobs, "db_cn1000", self.db_cn1000), \
             patch.object(myjobs, "db_bind", self.db_bind), \
             patch.object(myjobs, "db_user", self.db_user), \
             patch.object(myjobs, "db_bp", self.db_bp), \
             patch.object(myjobs, "get_watermark", return_value={"cn1000_pp": 8000.0}), \
             patch.object(myjobs, "sync_cn1000", mock_sync), \
             patch.object(myjobs, "multi_update_users_info_async", mock_info), \
             patch.object(myjobs, "multi_update_users_bps_async", mock_bps):
            res = asyncio.run(myjobs.job_catchup_eligible_bps.__wrapped__(cutoff_utc=cutoff))

        # active_cn1000 == 2 < 1000 triggers safety sync_cn1000(full_refresh=True)
        mock_sync.assert_awaited_once_with(full_refresh=True)
        # Only non-CN#1000 verified user 404 had stale user.updated_at (403 already fresh at 20:03Z)
        mock_info.assert_awaited_once_with([404])
        # Only CN#1000 stale user 402 and eligible verified user 403 have their BPs retried!
        mock_bps.assert_awaited_once_with([402, 403])
        self.assertIn("合格池3人", res)
        self.assertIn("跳过已更新1个", res)

    def test_verify_and_advance_watermark_holds_on_primary_and_records_issue_on_catchup(self):
        from datetime import datetime, timedelta, timezone
        import ATRIlib.Manager.RenderQueueManager as rq_mod
        from ATRIlib.DB.Mongodb import BEIJING_TZ, beijing_today_str

        today_str = beijing_today_str()
        two_days_ago = (datetime.now(BEIJING_TZ) - timedelta(days=2)).strftime("%Y-%m-%d")
        yesterday = (datetime.now(BEIJING_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
        cutoff = datetime(2026, 12, 23, 20, 2, 0, tzinfo=timezone.utc)

        self.db_watermark.collection.insert_one(
            {"_id": "global", "watermark_date": two_days_ago, "cn1000_pp": 8000.0}
        )
        # Seed 1000 active CN#1000 players; user 1000 is stale!
        for rank in range(1, 1001):
            self.db_cn1000.collection.insert_one(
                {"user_id": rank, "country_rank": rank, "active": True}
            )
            ts = "2026-12-23T20:05:00Z" if rank < 1000 else "2026-12-23T17:00:00Z"
            self.db_bp.collection.insert_one({"id": rank, "updated_at": ts})

        # 1) Primary pass (force_advance_on_issue=False): holds watermark, no issue doc yet
        r1 = rq_mod.verify_and_advance_watermark(cutoff, force_advance_on_issue=False)
        self.assertFalse(r1["advanced"])
        self.assertFalse(r1["recorded_issue"])
        self.assertEqual(rq_mod.get_watermark()["watermark_date"], two_days_ago)
        self.assertIsNone(self.db_daily_issues.collection.find_one({"_id": today_str}))

        # 2) Catch-up pass (force_advance_on_issue=True): records issue & advances watermark to yesterday
        r2 = rq_mod.verify_and_advance_watermark(cutoff, force_advance_on_issue=True)
        self.assertTrue(r2["advanced"])
        self.assertTrue(r2["recorded_issue"])
        self.assertEqual(rq_mod.get_watermark()["watermark_date"], yesterday)
        issue = self.db_daily_issues.collection.find_one({"_id": today_str})
        self.assertIsNotNone(issue)
        self.assertEqual(issue["missing_count"], 1)
        self.assertEqual(issue["missing_user_ids"], [1000])
        self.assertEqual(issue["reasons"], ["missing_bp:1"])
        self.assertFalse(issue["resolved"])
        self.assertEqual(issue["watermark_before"], two_days_ago)
        self.assertEqual(issue["watermark_after"], yesterday)

        # 3) After missing player is backfilled, re-checking marks today's issue resolved=True
        self.db_bp.collection.update_one({"id": 1000}, {"$set": {"updated_at": "2026-12-23T22:10:00Z"}})
        r3 = rq_mod.verify_and_advance_watermark(cutoff, force_advance_on_issue=False)
        self.assertTrue(r3["advanced"])
        self.assertFalse(r3["recorded_issue"])
        issue_after = self.db_daily_issues.collection.find_one({"_id": today_str})
        self.assertTrue(issue_after["resolved"])
        status = rq_mod.get_render_queue_status()
        self.assertEqual(status["counts"]["unresolved_issues"], 0)
        self.assertEqual(len(status["daily_issues"]), 1)


if __name__ == "__main__":
    unittest.main()
