"""Synthetic callbacks exercise the real signature and the dispatcher without a network."""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from agent_relay import cli, transport, tunnel
from agent_relay import dispatch as d
from agent_relay import dot_events as ev
from agent_relay import mailbox as m


class DotTests(unittest.TestCase):
    def setUp(self):
        self.db = m.connect(":memory:")
        self.addCleanup(self.db.close)
        m.set_flag(self.db, "paired", True)
        self.db.execute("INSERT INTO settings VALUES('dot_name','Example Dot')")
        self.cfg = {
            "id": "7" * 32,
            "room": "test-room",
            "name": "Example Bot",
            "prefix": "/example",
        }
        self.sid = str(uuid.uuid4())
        self.time = 1800000000000
        self.items = {}
        self.posts = []
        self.code = 202
        self.valid = True
        self.key = base64.b64encode(bytes(range(32))).decode()
        self.params = {
            "name": ev.EVENT,
            "arguments": {"room": self.cfg["room"]},
            "delivery": {
                "mode": "webhook",
                "url": "https://chatgpt.com/events/example",
                "secret": "whsec_" + self.key,
            },
        }
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("CODEX_THREAD_ID", None)
        self.enterContext(patch.object(m, "now", side_effect=lambda: self.time))
        self.enterContext(patch.object(transport, "vault", side_effect=self.vault))
        self.enterContext(patch.object(transport, "tls", return_value=object()))
        connection = MagicMock()
        connection.request.side_effect = self.request
        connection.getresponse.side_effect = self.response
        self.enterContext(patch.object(ev.http.client, "HTTPSConnection", return_value=connection))

    def vault(self, cfg, action, data=None):
        account = cfg["id"]
        if action == "load":
            return self.items.get(account)
        if action == "store":
            self.items[account] = data
        if action == "delete":
            self.items.pop(account, None)

    def request(self, method, path, body, headers):
        self.assertEqual((method, path), ("POST", "/events/example"))
        self.posts.append((body, headers))

    def response(self):
        message = json.loads(self.posts[-1][0])
        raw = json.dumps(
            {"challenge": message.get("challenge") if self.valid else "wrong"}
        ).encode()
        return SimpleNamespace(status=self.code, read=lambda _: raw)

    def subscribe(self, **kwargs):
        return ev.subscribe(self.db, self.cfg, dict(self.params, **kwargs))

    def rpc(self, method, params):
        return ev.rpc(self.db, self.cfg, dict(jsonrpc="2.0", id=12, method=method, params=params))

    def signature(self, i, key):
        body, h = self.posts[i]
        prefix = f"{h['webhook-id']}.{h['webhook-timestamp']}.".encode()
        expected = hmac.new(base64.b64decode(key), prefix + body, hashlib.sha256).digest()
        self.assertIn("v1," + base64.b64encode(expected).decode(), h["webhook-signature"].split())

    def test_discovery(self):
        self.assertIn("events", self.rpc("initialize", {})["result"]["capabilities"])
        self.assertIn("2026-07-28", self.rpc("server/discover", {})["result"]["supportedVersions"])
        self.assertEqual(self.rpc("events/list", {})["result"]["events"][0]["name"], ev.EVENT)
        self.assertEqual(
            [t["name"] for t in self.rpc("tools/list", {})["result"]["tools"]], ["ack_relay_event"]
        )
        self.assertEqual(self.rpc("tools/call", {"name": "read"})["error"]["code"], -32601)
        self.assertIsNone(ev.rpc(self.db, self.cfg, {"method": "notifications/initialized"}))

    def test_default_requires_explicit_config(self):
        with self.assertRaises(m.Error):
            m.ask(self.db, "bot", None, "test")
        m.set_default(self.db, "bot", "dot")
        with self.assertRaises(m.Error):
            m.ask(self.db, "bot", None, "test")
        m.set_flag(self.db, "dot_name", False)
        self.assertIn("error", self.rpc("events/subscribe", self.params))
        with self.assertRaises(m.Error):
            m.actor(self.db, "dot")
        self.assertFalse(self.posts)

    def test_bad_metadata_refused_without_network(self):
        for change in [
            {"name": "unknown"},
            {"arguments": {"room": "other"}},
            {"ttlMs": 0},
            {"ttlMs": True},
            {"ttlMs": -1},
            {"delivery": {}},
            {"delivery": dict(self.params["delivery"], secret="whsec_Zm9v")},
        ]:
            self.assertIn("error", self.rpc("events/subscribe", dict(self.params, **change)))
        for url in [
            "http://chatgpt.com/path",
            "https://127.0.0.1/",
            "https://user@chatgpt.com",
            "https://chatgpt.com:8443/foo",
            "https://chatgpt.com.example.org",
            "https://test.openai.com/a#b",
            "https://openai.com/\n",
        ]:
            changed = dict(self.params["delivery"], url=url)
            self.assertIn(
                "error", self.rpc("events/subscribe", dict(self.params, delivery=changed))
            )
        self.assertFalse(self.posts)
        self.assertFalse(self.items)

    def test_challenge_failure_is_sanitized(self):
        self.valid = False
        out = self.rpc("events/subscribe", self.params)
        self.assertEqual(out["error"]["code"], -32015)
        self.assertNotIn(self.key, json.dumps(out))
        self.assertFalse(self.items)
        self.code = 302
        self.valid = True
        with self.assertRaises(ev.VerificationError):
            self.subscribe()
        self.assertIsNone(m.dot_active(self.db))

    def test_mcp_timestamp_belongs_to_event_not_job(self):
        self.subscribe()
        m.ask(self.db, "bot", "dot", "delayed")
        self.time += 350000
        self.code = 503
        d.step(self.db, self.cfg)
        first = json.loads(self.posts[-1][0])
        self.assertEqual(first["timestamp"], ev.iso(self.time))
        self.time += 3000
        self.code = 200
        d.step(self.db, self.cfg)
        self.assertEqual(first, json.loads(self.posts[-1][0]))
        self.time += 90000
        d.step(self.db, self.cfg)
        renewed = json.loads(self.posts[-1][0])
        self.assertNotEqual(first["eventId"], renewed["eventId"])
        self.assertEqual(renewed["timestamp"], ev.iso(self.time))
        self.assertEqual(
            self.db.execute("SELECT queued FROM letters").fetchone()[0], self.time - 443000
        )

    def test_pair_blocks_only_jobs_involving_bot(self):
        self.subscribe()
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            m.ask(self.db, "self", "dot", "other route")
        args = SimpleNamespace(cmd="pair", form=True)
        with (
            patch.object(cli.pairing, "local_pair", return_value=("url", "key")) as pair,
            patch.object(transport, "configure") as configure,
        ):
            self.assertTrue(cli.handle(self.db, self.cfg, args)["paired"])
            m.ask(self.db, "dot", "bot", "bot route")
            with self.assertRaises(m.Error):
                cli.handle(self.db, self.cfg, args)
            pair.assert_called_once()
            configure.assert_called_once()

    def test_signed_notification_and_private_storage(self):
        sub = self.subscribe()
        self.signature(0, self.key)
        self.assertEqual(sub["id"], self.posts[0][1]["X-MCP-Subscription-Id"])
        m.ask(self.db, "bot", "dot", "private text")
        self.assertTrue(d.step(self.db, self.cfg))
        body, h = self.posts[1]
        self.signature(1, self.key)
        self.assertNotIn(b"private text", body)
        payload = json.loads(body)
        self.assertEqual(payload["eventId"], h["webhook-id"])
        self.assertEqual(payload["name"], ev.EVENT)
        self.assertEqual(
            payload["data"], dict(room="test-room", kind="message", ticket=h["webhook-id"])
        )
        self.assertEqual(self.db.execute("SELECT state FROM letters").fetchone()[0], "notified")
        dump = "".join(self.db.iterdump())
        self.assertNotIn(self.params["delivery"]["url"], dump)
        self.assertNotIn(self.key, dump)
        self.assertNotIn(self.cfg["id"], self.items)

    def test_renew_rotation_and_original_delivery_id(self):
        first = self.subscribe(ttlMs=10000)
        self.time += 50
        second = self.subscribe(ttlMs=None)
        self.assertEqual(first["id"], second["id"])
        self.assertGreater(second["refreshBefore"], first["refreshBefore"])
        self.assertEqual(len(self.posts), 1)
        other = base64.b64encode(b"2" * 32).decode()
        self.params["delivery"]["secret"] = "whsec_" + other
        self.subscribe()
        self.subscribe()
        self.assertEqual(len(self.posts), 2)
        m.ask(self.db, "bot", "dot", "hello")
        self.code = 503
        d.step(self.db, self.cfg)
        self.signature(2, self.key)
        self.signature(2, other)
        self.time += ev.ROTATION + 1
        self.code = 204
        d.step(self.db, self.cfg)
        self.signature(3, other)
        self.assertEqual(len(self.posts[3][1]["webhook-signature"].split()), 1)
        self.assertEqual(self.posts[2][0], self.posts[3][0])

    def test_expiry_wait_does_not_block_other_mail(self):
        self.subscribe(ttlMs=5000)
        m.ask(self.db, "bot", "dot", "waiting")
        self.time += 5001
        self.assertIsNone(d.reserve(self.db))
        self.assertGreater(d.next_due(self.db), self.time)
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            m.ask(self.db, "self", "bot", "other")
        self.assertEqual(d.reserve(self.db)["target"], "bot")
        self.subscribe()
        item = d.reserve(self.db)
        self.assertEqual(item["target"], "dot")
        self.assertNotIn("body", item)
        self.assertIsNone(item["sid"])

    def test_dot_lost_callback_rejects_rebind(self):
        self.subscribe()
        m.ask(self.db, "dot", "bot", "test")
        alternate = dict(self.params["delivery"], url="https://chatgpt.com/events/other")
        for _ in range(2):
            self.assertEqual(self.rpc("events/unsubscribe", self.params)["result"], {})
        self.assertFalse(self.items)
        self.assertIsNone(m.dot_active(self.db))
        with self.assertRaises(m.Error):
            self.subscribe(delivery=alternate)
        with self.assertRaises(m.Error):
            ev.retire(self.db, self.cfg)
        self.subscribe()
        with self.assertRaises(m.Error):
            ev.retire(self.db, self.cfg)

    def test_retire_after_unsubscribe(self):
        self.subscribe()
        unknown = dict(self.params["delivery"], url="https://openai.com/another")
        self.rpc("events/unsubscribe", dict(self.params, delivery=unknown))
        self.assertTrue(m.dot_active(self.db))
        self.rpc("events/unsubscribe", self.params)
        ev.retire(self.db, self.cfg)
        self.assertIsNone(ev.current(self.db))

    def test_ack_is_idempotent_and_does_not_claim(self):
        self.subscribe()
        m.ask(self.db, "bot", "dot", "test")
        d.step(self.db, self.cfg)
        ref = self.posts[-1][1]["webhook-id"]
        args = {"name": "ack_relay_event", "arguments": {"ticket": ref}}
        for _ in range(2):
            self.assertIn("result", self.rpc("tools/call", args))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM events WHERE stage='receipt'").fetchone()[0], 1
        )
        self.time += 90001
        d.step(self.db, self.cfg)
        self.assertIn("error", self.rpc("tools/call", args))
        with self.assertRaises(m.Error):
            m.read(self.db, "dot", ref)
        new = self.posts[-1][1]["webhook-id"]
        self.assertNotEqual(new, ref)
        self.assertEqual(m.read(self.db, "dot", new)["text"], "test")
        with self.assertRaises(m.Error):
            m.read(self.db, "dot", new)
        self.time += 300000
        self.assertIsNone(d.reserve(self.db))

    def test_disable_gone_callback(self):
        self.subscribe()
        m.ask(self.db, "bot", "dot", "test")
        self.code = 410
        d.step(self.db, self.cfg)
        self.assertFalse(m.dot_active(self.db))
        self.assertEqual(self.db.execute("SELECT state FROM letters").fetchone()[0], "review")

    def test_dot_uuid8_opt_in_and_separation(self):
        self.subscribe()
        sid = "00112233-4455-8677-8899-aabbccddeeff"
        with patch.dict(os.environ, CODEX_THREAD_ID=sid):
            with self.assertRaises(m.Error):
                m.actor(self.db, "dot")
            m.dot_runtime(self.db, "uuid8")
            self.assertEqual(m.actor(self.db, "dot"), ("dot", False))
            with self.assertRaises(m.Error):
                m.actor(self.db, "bot")
            with self.assertRaises(m.Error):
                m.actor(self.db, "self", True)
            for invalid in (self.sid, "bad-id", sid.upper(), sid.replace("-8", "-7")):
                with patch.dict(os.environ, CODEX_THREAD_ID=invalid):
                    with self.assertRaises(m.Error):
                        m.actor(self.db, "dot")
            m.dot_runtime(self.db, "plain")
            m.actor(self.db, "self", True)
            with self.assertRaises(m.Error):
                m.dot_runtime(self.db, "uuid8")

    def test_dot_role_cannot_be_used_by_session(self):
        self.subscribe()
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            with self.assertRaises(m.Error):
                m.actor(self.db, "dot")
            with self.assertRaises(m.Error):
                m.ask(self.db, "self", "self", "hello")
            self.assertFalse(self.db.execute("SELECT 1 FROM sessions").fetchall())

    def deliver(self, target):
        item = d.reserve(self.db)
        self.assertEqual(item["target"], target)
        d.finish(self.db, item, True, "offline")
        return item["ticket"]

    def test_default_both_directions_and_override(self):
        self.subscribe()
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            with m.write(self.db):
                alias = m.actor(self.db, "self", create=True)[0]
        m.set_default(self.db, "bot", "dot")
        self.assertEqual(cli.routes(self.db, self.cfg)["default_to"]["bot"], "dot")
        self.assertEqual(m.ask(self.db, "bot", alias, "addressed")["to"], alias)
        self.deliver(alias)
        for sender, dest in [("bot", "dot"), ("dot", "bot")]:
            job = m.ask(self.db, sender, None, "probe")
            self.assertTrue(m.ask(self.db, sender, None, "probe")["duplicate"])
            request = self.deliver(dest)
            if sender == "bot":
                m.set_default(self.db, "bot", alias)
            with self.assertRaises(m.Error):
                m.read(self.db, sender, request)
            self.assertEqual(m.read(self.db, dest, request)["job"], job["job"])
            m.reply(self.db, dest, request, "answer")
            with self.assertRaises(m.Error):
                m.reply(self.db, dest, request, "again")
            result = self.deliver(sender)
            self.assertEqual(m.read(self.db, sender, result)["text"], "answer")
            self.assertTrue(m.close(self.db, sender, result)["closed"])
        m.set_default(self.db, "bot", "none")
        with self.assertRaises(m.Error):
            m.ask(self.db, "bot", None, "missing")

    def test_direct_session_dot_without_bot(self):
        self.subscribe()
        m.set_flag(self.db, "paired", False)
        m.set_default(self.db, "self", "dot")
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            alias = m.ask(self.db, "self", None, "hello")["from"]
        req = self.deliver("dot")
        m.read(self.db, "dot", req)
        m.reply(self.db, "dot", req, "yes")
        with patch.dict(os.environ, CODEX_THREAD_ID=self.sid):
            ref = self.deliver(alias)
            m.read(self.db, "self", ref)
            m.close(self.db, "self", ref)
        m.set_default(self.db, "dot", alias)
        m.ask(self.db, "dot", None, "reverse")
        self.deliver(alias)

    def test_sync_and_fallback(self):
        self.subscribe()
        for sender, dest in [("dot", "bot"), ("bot", "dot")]:
            token = "b" * 16
            job = m.ask(self.db, sender, dest, "test", (token, 30000))
            req = self.deliver(dest)
            m.read(self.db, dest, req)
            self.assertEqual(m.reply(self.db, dest, req, "answer")[1], token)
            offer = m.offer(self.db, sender, job["job"], token)
            self.assertEqual(offer["mode"], "sync")
            if sender == "bot":
                self.time += 30001
                result = self.deliver(sender)
                self.assertNotEqual(offer["ticket"], result)
                m.read(self.db, sender, result)
                m.close(self.db, sender, result)
            else:
                m.close(self.db, sender, offer["ticket"])
            self.assertIsNone(d.reserve(self.db))

    def test_tunnel_preflight_and_service(self):
        cfg = dict(self.cfg, tunnel_client="/example/tunnel")
        pair = ("tunnel_" + "d" * 16, "sk-" + "s" * 20)
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            with self.assertRaises(m.Error):
                tunnel.configure(self.db, cfg, pair)
        self.assertFalse(self.items)
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as test:
            tunnel.configure(self.db, cfg, pair)
            self.assertNotIn(pair[1], str(test.call_args.args))
        with tempfile.TemporaryDirectory() as folder:
            cfg["prefix"] = str(Path(folder) / "different folder")
            with patch.object(subprocess, "Popen") as start, tunnel.Manager(cfg) as tm:
                start.return_value.poll.return_value = None
                tm.check(self.db)
                self.assertIn("./bin/agent-relay mcp", start.call_args.args[0])
                self.assertNotIn(pair[1], str(start.call_args.args))
                self.assertNotIn("CODEX_THREAD_ID", start.call_args.kwargs["env"])
            start.return_value.terminate.assert_called_once()
