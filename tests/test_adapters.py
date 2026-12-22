import http.client
import json
import os
import socket
import subprocess
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from agent_relay import cli
from agent_relay import dispatch as d
from agent_relay import mailbox as m
from agent_relay import transport as t


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.ref = m.ticket()
        self.sid = str(uuid.uuid4())
        self.cfg = {
            "room": "demo",
            "prefix": "/tmp/quoted directory",
            "codex": "codex",
            "id": "a" * 32,
        }
        self.fake = ["https://api2.cursor.sh/example", "test-only-" + str(uuid.uuid4())]

    def test_host(self):
        for url in (
            "http://api2.cursor.sh/x",
            "https://api2.cursor.sh.other/x",
            "https://localhost/x",
            "https://a@api2.cursor.sh/x",
            "https://api2.cursor.sh:443/x",
            "https://api2.cursor.sh/x#f",
        ):
            with self.assertRaises(m.Error):
                t.destination(url, self.fake[1])
        self.assertEqual(t.destination(*self.fake), ("api2.cursor.sh", "/example"))

    def test_credentials(self):
        for key in ("a", "a" * 20 + "\n", "sk-" + "x" * 32, "x" * 5000):
            with self.assertRaises(m.Error):
                t.destination(self.fake[0], key)

    def test_non_public_destination(self):
        with patch.object(socket, "getaddrinfo", return_value=[(0, 0, 0, 0, ("127.0.0.1", 443))]):
            with self.assertRaises(m.Error):
                t.tls("example.invalid", None)

    def test_vault_no_secret_in_argv(self):
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            t.vault(self.cfg, "store", self.fake)
            self.assertNotIn(self.fake[1], str(run.call_args.args))
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), self.fake)

    def test_webhook_contract(self):
        with (
            patch.object(t, "vault", return_value=self.fake),
            patch.object(t, "tls"),
            patch.object(http.client, "HTTPSConnection") as ctor,
        ):
            client = ctor.return_value
            for code, expected in [
                (200, (True, False)),
                (302, (False, False)),
                (403, (False, False)),
                (429, (False, True)),
                (503, (False, True)),
            ]:
                client.getresponse.return_value.status = code
                ok, _, retry = t.notify(
                    self.cfg, {"target": "bot", "ticket": self.ref, "body": "private"}
                )
                self.assertEqual((ok, retry), expected)
                args = client.request.call_args
                self.assertEqual(
                    json.loads(args.kwargs["body"]),
                    {"room": "demo", "ticket": self.ref, "kind": "message"},
                )
                self.assertEqual(args.kwargs["headers"]["Authorization"], "Bearer " + self.fake[1])
                self.assertEqual(args.args, ("POST", "/example"))

    def test_codex_queue(self):
        with patch.object(
            subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout=b"", stderr=b"warning"),
        ) as run:
            result = t.notify(
                self.cfg,
                {
                    "sid": self.sid,
                    "target": "codex-12345678",
                    "ticket": self.ref,
                    "body": "PRIVATE BODY",
                },
            )
            self.assertEqual(result, (True, "queue-resume-warning", False))
            args = run.call_args.args[0]
            self.assertEqual(args[1:5], ["queue", "--thread", self.sid, "--message"])
            self.assertNotIn("PRIVATE BODY", args[5])
            self.assertIn("'/tmp/quoted directory/bin/agent-relay'", args[5])
            self.assertIn(self.ref, args[5])
            self.assertEqual(args[-1], "--resume")

    def test_wrong_queue_response(self):
        output = ("for thread " + str(uuid.uuid4())).encode()
        with patch.object(
            subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=output, stderr=b"")
        ):
            self.assertEqual(t.codex(self.cfg, self.ref, self.sid), (False, "wrong-session", False))

    def test_no_notification_on_bad_ticket(self):
        with patch.object(t, "bot") as bot:
            with self.assertRaises(m.Error):
                t.notify(self.cfg, {"ticket": "not an event", "target": "bot"})
            bot.assert_not_called()

    def test_retry_message_never_leaks_credentials(self):
        db = m.connect(":memory:")
        self.addCleanup(db.close)
        m.set_flag(db, "paired", True)
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            m.ask(db, "self", None, "a")
        with patch.object(t, "notify", side_effect=OSError(self.fake[1])):
            d.step(db, self.cfg)
        self.assertNotIn(
            self.fake[1], str([tuple(row) for row in db.execute("SELECT * FROM events")])
        )

    def test_metadata_output(self):
        db = m.connect(":memory:")
        self.addCleanup(db.close)
        m.set_flag(db, "paired", True)
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            m.ask(db, "self", None, "secret body")
        for cmd in ("status", "history", "sessions"):
            out = cli.handle(db, self.cfg, SimpleNamespace(cmd=cmd, job=None))
            self.assertNotIn("secret body", str(out))
            self.assertNotIn(self.sid, str(out))

    def test_no_prune_pending(self):
        db = m.connect(":memory:")
        self.addCleanup(db.close)
        m.set_flag(db, "paired", True)
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            m.ask(db, "self", None, "a")
        with patch.object(m, "now", return_value=9999999999999):
            self.assertEqual(
                cli.handle(db, self.cfg, SimpleNamespace(cmd="prune", older_than_days=1))[
                    "removed"
                ],
                0,
            )

    def test_cli_wait_bounds(self):
        for n in (-1, 31):
            with self.assertRaises(m.Error):
                d.ask(None, "self", None, "test", n, 20)
