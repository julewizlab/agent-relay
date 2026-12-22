"""Audit and pairing tests with explicitly synthetic traffic."""

import http.client
import json
import os
import re
import subprocess
import sys
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from agent_relay import dispatch as d
from agent_relay import mailbox as m
from examples.audit import audit


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.db = m.connect(":memory:")
        self.addCleanup(self.db.close)
        m.set_flag(self.db, "paired", True)
        self.sid = str(uuid.uuid4())
        env = patch.dict(os.environ, CODEX_THREAD_ID=self.sid)
        env.start()
        self.addCleanup(env.stop)

    def receiver(self, role, stand_in):
        item = d.reserve(self.db)
        receipt = {"bot": "http-200", "dot": "dot-http-202", "self": "queue"}[role]
        d.finish(self.db, item, True, "offline-simulator" if stand_in else receipt)
        if role in ("bot", "dot"):
            os.environ.pop("CODEX_THREAD_ID", None)
        else:
            os.environ["CODEX_THREAD_ID"] = self.sid
        m.read(self.db, role, item["ticket"])
        return item["ticket"]

    def fixture(self, stand_in=False, bad=False):
        address = None
        for role, other, tag in [("self", "bot", "LAB-C01"), ("bot", "self", "LAB-G01")]:
            meta = m.ask(self.db, role, address, f"{tag}: 10*8-4")
            if role == "self":
                address = meta["from"]
            ref = self.receiver(other, stand_in)
            m.reply(self.db, other, ref, tag + ("=77" if bad else "=76"))
            ref = self.receiver(role, stand_in)
            m.close(self.db, role, ref)
            if other == "bot":
                os.environ.pop("CODEX_THREAD_ID", None)

    def dot_fixture(self, sync=False):
        os.environ.pop("CODEX_THREAD_ID", None)
        self.db.execute("INSERT INTO settings VALUES('dot_name','test')")
        self.db.execute(
            "INSERT INTO dot_subscription VALUES(1,'example',?,?)", (m.now() + 60000, m.now())
        )
        m.set_default(self.db, "bot", "dot")
        for sender, target, case in [("dot", "bot", "LAB-D01"), ("bot", "dot", "LAB-G01")]:
            wait = ("a" * 16, 30000) if sync else None
            info = m.ask(self.db, sender, None, case + ": 10*8-4", wait)
            request = self.receiver(target, False)
            m.reply(self.db, target, request, case + "=76")
            ticket = (
                m.offer(self.db, sender, info["job"], wait[0])["ticket"]
                if sync
                else self.receiver(sender, False)
            )
            m.close(self.db, sender, ticket)

    def test_dot_bot_receipts(self):
        self.dot_fixture()
        self.assertTrue(audit(self.db, "LAB", 1, 0, "dot-bot")["passed"])

    def test_dot_pair_mismatch(self):
        self.dot_fixture()
        self.assertFalse(audit(self.db, "LAB", 1, 1, "session-dot")["passed"])

    def test_sync_requires_opt_in(self):
        self.dot_fixture(True)
        self.assertFalse(audit(self.db, "LAB", 1, 0, "dot-bot")["passed"])
        self.db.rollback()
        self.assertTrue(audit(self.db, "LAB", 1, 0, "dot-bot", True)["passed"])

    def test_ledger_synthetic_positive_fixture(self):
        self.fixture()
        result = audit(self.db, "LAB", 1, 1)
        self.assertTrue(result["passed"])
        self.assertNotIn(self.sid, json.dumps(result))
        self.assertNotIn("10*8", json.dumps(result))

    def test_reject_offline(self):
        self.fixture(stand_in=True)
        self.assertFalse(audit(self.db, "LAB", 1, 1)["passed"])

    def test_reject_bad_answer(self):
        self.fixture(bad=True)
        self.assertFalse(audit(self.db, "LAB", 1, 1)["passed"])

    def test_reject_missing_cases(self):
        self.fixture()
        self.assertFalse(audit(self.db, "LAB", 10, 3)["passed"])

    def test_reject_empty(self):
        result = audit(self.db, "LAB", 10, 3)
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["all_closed"])
        self.assertFalse(result["checks"]["all_verified"])

    def test_reject_duplicate_actions(self):
        self.fixture()
        row = self.db.execute("SELECT * FROM events WHERE stage='close' LIMIT 1").fetchone()
        m.record(self.db, row["job"], row["phase"], row["stage"], row["at"], row["detail"])
        self.assertFalse(audit(self.db, "LAB", 1, 1)["passed"])


class PairingTest(unittest.TestCase):
    def test_form_must_match_origin_and_challenge(self):
        script = Path(__file__).resolve().parents[1] / "src/agent_relay"
        code = "import sys;sys.path.insert(0,sys.argv[1]);import pairing;assert pairing.local_pair('Test',timeout=6)==('fixture','dummy')"
        p = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", code, str(script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        def cleanup():
            if p.poll() is None:
                p.kill()
            p.communicate()

        self.addCleanup(cleanup)
        link = urlsplit(p.stdout.readline().strip())
        self.assertEqual(link.hostname, "127.0.0.1")

        def req(origin=None, challenge=""):
            with closing(http.client.HTTPConnection(link.hostname, link.port, timeout=3)) as c:
                if origin is None:
                    c.request("GET", link.path)
                else:
                    data = urlencode(dict(request=challenge, value="fixture", credential="dummy"))
                    c.request(
                        "POST",
                        link.path,
                        body=data,
                        headers={
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Origin": origin,
                        },
                    )
                result = c.getresponse()
                return result.status, result.read().decode()

        ok, form = req()
        self.assertEqual(ok, 200)
        challenge = re.search('name="request" value="([^"]+)"', form)[1]
        origin = "http://" + link.netloc
        self.assertEqual(req("https://example.invalid", challenge)[0], 403)
        self.assertEqual(req(origin, "wrong")[0], 400)
        self.assertEqual(req(origin, challenge)[0], 200)
        self.assertEqual(p.wait(timeout=4), 0)
