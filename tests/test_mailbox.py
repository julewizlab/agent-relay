import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_relay import dispatch as d
from agent_relay import mailbox as m


class MailboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "box.sqlite"
        self.db = m.connect(self.path)
        self.addCleanup(self.db.close)
        m.set_flag(self.db, "paired", True)
        self.sid = str(uuid.uuid4())
        self.other = str(uuid.uuid4())
        env = patch.dict(os.environ, CODEX_THREAD_ID=self.sid)
        env.start()
        self.addCleanup(env.stop)
        self.t = 1750000000000
        clock = patch.object(m, "now", side_effect=lambda: self.t)
        clock.start()
        self.addCleanup(clock.stop)

    def bot(self):
        os.environ.pop("CODEX_THREAD_ID", None)

    def session(self):
        os.environ["CODEX_THREAD_ID"] = self.sid

    def ask(self, text="one", wait=None):
        return m.ask(self.db, "self", None, text, wait)

    def deliver(self):
        item = d.reserve(self.db)
        d.finish(self.db, item, True, "test")
        return item["ticket"]

    def n(self, table):
        return self.db.execute("SELECT count(*) FROM " + table).fetchone()[0]

    def answered(self, wait=None):
        j = self.ask(wait=wait)
        q = self.deliver()
        self.bot()
        m.read(self.db, "bot", q)
        result, token = m.reply(self.db, "bot", q, "two")
        self.session()
        self.assertEqual(result["job"], j["job"])
        return j, token

    def test_round_trip_both_ways(self):
        job, _ = self.answered()
        token = self.deliver()
        letter = m.read(self.db, "self", token)
        self.assertEqual((letter["text"], letter["original"]), ("two", "one"))
        m.close(self.db, "self", token)
        self.bot()
        j = m.ask(self.db, "bot", job["from"], "reverse")
        r = self.deliver()
        self.session()
        self.assertEqual(m.read(self.db, "self", r)["text"], "reverse")
        m.reply(self.db, "self", r, "yes")
        token = self.deliver()
        self.bot()
        self.assertEqual(m.read(self.db, "bot", token)["text"], "yes")
        self.assertEqual(m.close(self.db, "bot", token)["job"], j["job"])
        self.assertIsNone(d.reserve(self.db))
        self.assertEqual(self.n("jobs"), 2)

    def test_no_empty_or_large_body(self):
        for s in (" ", "bad\0message", "文" * 8001):
            with self.assertRaises(m.Error):
                self.ask(s)
        self.assertEqual(self.n("sessions"), 0)

    def test_invalid_dest_rolls_back(self):
        with self.assertRaises(m.Error):
            m.ask(self.db, "self", "missing", "hello")
        self.assertEqual(self.n("sessions"), 0)

    def test_unknown_reverse_target(self):
        self.bot()
        for target in (None, "missing", "bot"):
            with self.assertRaises(m.Error):
                m.ask(self.db, "bot", target, "hello")
        self.assertEqual(self.n("jobs"), 0)

    def test_session_identity(self):
        with self.assertRaises(m.Error):
            m.actor(self.db, "bot")
        for value in ("", "bad", "x" * 36):
            os.environ["CODEX_THREAD_ID"] = value
            with self.assertRaises(m.Error):
                self.ask()
        self.assertEqual(self.n("sessions"), 0)

    def test_disabled_preserved(self):
        j, _ = self.answered()
        with self.assertRaises(m.Error):
            m.enable(self.db, False)
        t = self.deliver()
        m.read(self.db, "self", t)
        m.close(self.db, "self", t)
        m.enable(self.db, False)
        with self.assertRaises(m.Error):
            self.ask()
        self.assertEqual(m.enable(self.db, True)["address"], j["from"])
        self.assertNotEqual(self.ask()["job"], j["job"])

    def test_address_collision(self):
        alias = "codex-" + m.hashlib.sha256(self.sid.encode()).hexdigest()[:8]
        self.db.execute("INSERT INTO sessions VALUES(?,?,?,1)", (alias, self.other, 1))
        self.assertNotEqual(self.ask()["from"], alias)

    def test_repeated_same_question(self):
        j = self.ask()
        self.assertTrue(j["registered_now"])
        self.assertTrue(self.ask()["duplicate"])
        self.assertFalse(self.ask("different")["registered_now"])
        self.assertEqual(self.n("jobs"), 2)

    def test_multiple_sessions_same_text(self):
        first, _ = self.answered()
        ref = self.deliver()
        os.environ["CODEX_THREAD_ID"] = self.other
        second = self.ask()
        self.assertNotEqual(first["from"], second["from"])
        for action in (m.read, m.close):
            with self.assertRaises(m.Error):
                action(self.db, "self", ref)
        self.session()
        self.assertEqual(m.read(self.db, "self", ref)["job"], first["job"])

    def test_claim_and_reply_once(self):
        self.ask()
        t = self.deliver()
        self.bot()
        with self.assertRaises(m.Error):
            m.reply(self.db, "bot", t, "x")
        m.read(self.db, "bot", t)
        with self.assertRaises(m.Error):
            m.read(self.db, "bot", t)
        m.reply(self.db, "bot", t, "x")
        with self.assertRaises(m.Error):
            m.reply(self.db, "bot", t, "x")
        self.assertEqual(self.n("letters"), 2)

    def test_first_use_concurrency(self):
        def send(_):
            with closing(m.connect(self.path)) as db:
                return m.ask(db, "self", None, "hello")

        with ThreadPoolExecutor(max_workers=8) as pool:
            out = list(pool.map(send, range(20)))
        self.assertEqual(len({row["job"] for row in out}), 1)
        self.assertEqual(sum(row["registered_now"] for row in out), 1)
        self.assertEqual(self.n("sessions"), 1)

    def test_claim_concurrency(self):
        self.ask()
        t = self.deliver()
        self.bot()

        def claim(_):
            with closing(m.connect(self.path)) as db:
                try:
                    m.read(db, "bot", t)
                    return 1
                except m.Error:
                    return 0

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(claim, range(10))), 1)

    def test_no_registration_before_pair(self):
        m.set_flag(self.db, "paired", False)
        with self.assertRaises(m.Error):
            self.ask()
        self.assertEqual(self.n("sessions"), 0)

    def test_pause(self):
        self.ask()
        m.set_flag(self.db, "paused", True)
        self.assertIsNone(d.reserve(self.db))
        with self.assertRaises(m.Error):
            self.ask("another")
        m.set_flag(self.db, "paused", False)
        self.assertTrue(d.reserve(self.db))

    def test_limits(self):
        self.ask()
        with self.assertRaises(m.Error):
            m.ask(self.db, "self", None, "different", limit=1)
        self.t += 3600001
        m.ask(self.db, "self", None, "different", limit=1)

    def test_sync(self):
        j, token = self.answered(("a" * 16, 30000))
        self.assertIsNone(d.reserve(self.db))
        self.assertIsNone(m.offer(self.db, "self", j["job"], "b" * 16))
        offer = m.offer(self.db, "self", j["job"], token)
        self.assertEqual(offer["text"], "two")
        with self.assertRaises(m.Error):
            m.read(self.db, "self", offer["ticket"])
        self.assertEqual(m.close(self.db, "self", offer["ticket"])["mode"], "sync")
        with self.assertRaises(m.Error):
            m.close(self.db, "self", offer["ticket"])
        self.t += 90000
        self.assertIsNone(d.reserve(self.db))

    def test_sync_fallback_late_confirm(self):
        j, token = self.answered(("a" * 16, 30000))
        offer = m.offer(self.db, "self", j["job"], token)
        self.t += 30000
        t = self.deliver()
        self.assertNotEqual(t, offer["ticket"])
        with self.assertRaises(m.Error):
            m.close(self.db, "self", offer["ticket"])
        with self.assertRaises(m.Error):
            m.close(self.db, "self", t)
        m.read(self.db, "self", t)
        m.close(self.db, "self", t)
        self.assertEqual(self.n("letters"), 2)

    def test_crashed_waiter(self):
        j, token = self.answered(("a" * 16, 30000))
        self.t += 30000
        self.assertIsNone(m.offer(self.db, "self", j["job"], token))
        with closing(m.connect(self.path)) as db:
            self.assertEqual(d.reserve(db)["phase"], "result")

    def test_restart_recovers_lease(self):
        self.ask()
        a = d.reserve(self.db)
        self.assertIsNone(d.reserve(self.db))
        self.t += 60000
        with closing(m.connect(self.path)) as db:
            b = d.reserve(db)
        self.assertEqual(a["ticket"], b["ticket"])

    def test_renew_and_retire_ticket(self):
        self.ask()
        first = self.deliver()
        self.t += 89999
        self.assertIsNone(d.reserve(self.db))
        self.t += 1
        with closing(m.connect(self.path)) as db:
            second = d.reserve(db)
            d.finish(db, second, True, "test")
        self.bot()
        with self.assertRaises(m.Error):
            m.read(self.db, "bot", first)
        m.read(self.db, "bot", second["ticket"])
        self.t += 300001
        self.assertIsNone(d.reserve(self.db))

    def test_unclaimed_result(self):
        self.answered()
        t = self.deliver()
        self.t += 90001
        t2 = self.deliver()
        with self.assertRaises(m.Error):
            m.read(self.db, "self", t)
        self.assertEqual(m.read(self.db, "self", t2)["type"], "result")
        self.assertTrue(m.close(self.db, "self", t2)["closed"])

    def test_max_renewals(self):
        self.ask()
        for window in d.WINDOWS:
            self.deliver()
            self.t += window * 1000
        self.assertFalse(d.reserve(self.db))
        self.assertIsNone(d.reserve(self.db))
        self.assertEqual(self.db.execute("SELECT state FROM letters").fetchone()[0], "review")

    def test_review_recovery_rotates_without_replaying_work(self):
        job = self.ask()["job"]
        for window in d.WINDOWS:
            ref = self.deliver()
            with self.assertRaises(m.Error):
                d.retry_unclaimed(self.db, job)
            self.t += window * 1000
        self.assertFalse(d.reserve(self.db))
        self.assertEqual(d.retry_unclaimed(self.db, job)["phase"], "request")
        self.bot()
        with self.assertRaises(m.Error):
            m.read(self.db, "bot", ref)
        ref = self.deliver()
        m.read(self.db, "bot", ref)
        with self.assertRaises(m.Error):
            d.retry_unclaimed(self.db, job)
        m.reply(self.db, "bot", ref, "ok")
        self.session()
        for window in d.WINDOWS:
            ref = self.deliver()
            self.t += window * 1000
        self.assertFalse(d.reserve(self.db))
        self.assertEqual(d.retry_unclaimed(self.db, job)["phase"], "result")
        with self.assertRaises(m.Error):
            m.read(self.db, "self", ref)
        ref = self.deliver()
        m.read(self.db, "self", ref)
        m.close(self.db, "self", ref)
        self.assertEqual(self.n("jobs"), 1)
        self.assertEqual(self.n("letters"), 2)
        with self.assertRaises(m.Error):
            d.retry_unclaimed(self.db, job)

    def test_ack_after_reply(self):
        self.ask()
        item = d.reserve(self.db)
        self.bot()
        m.read(self.db, "bot", item["ticket"])
        m.reply(self.db, "bot", item["ticket"], "ok")
        d.finish(self.db, item, True, "test")
        self.assertEqual(d.reserve(self.db)["phase"], "result")
        self.assertEqual(
            self.db.execute("SELECT state FROM letters WHERE phase='request'").fetchone()[0], "done"
        )

    def test_max_retry(self):
        self.ask()
        for delay in (*d.BACKOFF, 0):
            item = d.reserve(self.db)
            d.finish(self.db, item, False, "timeout")
            self.t += delay * 1000
        self.assertIsNone(d.reserve(self.db))

    def test_nonretryable(self):
        self.ask()
        item = d.reserve(self.db)
        d.finish(self.db, item, False, "http-403", False)
        self.t += 9999999
        self.assertIsNone(d.reserve(self.db))
