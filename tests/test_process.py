"""Exercise real CLI, SQLite, and Unix datagrams using an isolated, offline mailbox."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from agent_relay import cli
from agent_relay import dispatch as d
from agent_relay import mailbox as m


class ProcessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="small path ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "state").mkdir()
        self.sid = str(uuid.uuid4())
        self.exe = self.root / "lib" / "agent_relay" / "entry.py"
        shutil.copytree(Path(cli.__file__).parent, self.exe.parent)
        (self.root / "settings.json").write_text(
            json.dumps(dict(prefix=str(self.root), room="test", hourly_limit=60))
        )
        self.db = m.connect(self.root / "state/mailbox.sqlite3")
        m.set_flag(self.db, "paired", True)
        self.addCleanup(self.db.close)
        # Bind short paths from inside the test prefix, as the CLI does.
        cwd = Path.cwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.root / "state")
        self.wake = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.wake.settimeout(5)
        self.wake.bind("wake.sock")
        self.addCleanup(self.wake.close)

    def call(self, *args, body=None, ok=True, wait=False):
        env = {"HOME": str(self.root), "PATH": "/bin:/usr/bin"}
        if "self" in args:
            env["CODEX_THREAD_ID"] = self.sid
        cmd = [sys.executable, "-I", "-S", "-B", str(self.exe), *args]
        if wait:
            p = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(lambda: (p.kill(), p.wait()) if p.poll() is None else None)
            p.stdin.write(body)
            p.stdin.close()
            p.stdin = None
            return p
        p = subprocess.run(
            cmd, env=env, capture_output=True, text=True, input=body, timeout=5, check=False
        )
        self.assertEqual(p.returncode, 0 if ok else 1, p.stderr)
        return json.loads(p.stdout) if ok else p.stderr

    def receive(self, role):
        # Status checks and reply notifications can wake an idle worker too.
        while True:
            self.wake.recv(1)
            item = d.reserve(self.db)
            if item:
                break
        d.finish(self.db, item, True, "simulated")
        return item["ticket"], self.call("read", role, item["ticket"])

    def test_sync_across_processes(self):
        p = self.call("ask", "self", body="one", wait=True)
        ref, letter = self.receive("bot")
        self.assertEqual(letter["text"], "one")
        self.call("reply", "bot", ref, body="two")
        out, err = p.communicate(timeout=4)
        self.assertEqual(p.returncode, 0, err)
        result = json.loads(out)
        self.assertEqual(result["mode"], "sync")
        self.assertEqual(result["text"], "two")
        self.call("close", "self", result["ticket"])
        self.assertEqual(self.call("status")["pending"], 0)

    def test_async_and_reverse(self):
        first = self.call("ask", "self", "--async", body="one")
        ref, q = self.receive("bot")
        self.call("reply", "bot", ref, body="ok")
        answer, _ = self.receive("self")
        self.call("close", "self", answer)
        self.call("ask", "bot", "--to", first["from"], "--async", body="two")
        ref, q = self.receive("self")
        self.assertEqual(q["text"], "two")
        self.call("reply", "self", ref, body="verified")
        answer, r = self.receive("bot")
        self.assertEqual(r["text"], "verified")
        self.call("close", "bot", answer)
        self.call("read", "bot", answer, ok=False)
        self.assertEqual(self.call("status")["pending"], 0)

    def test_no_implicit_identity(self):
        self.call("ask", "bot", "--async", body="no target", ok=False)
        self.assertEqual(self.call("sessions"), [])

    def test_dot_hybrid_both_ways(self):
        self.db.execute("INSERT INTO settings VALUES('dot_name','Test Dot')")
        self.db.execute(
            "INSERT INTO dot_subscription VALUES(1,'test',?,?)", (m.now() + 60000, m.now())
        )
        self.call("set-default", "bot", "dot")
        for sender, receiver in [("bot", "dot"), ("dot", "bot")]:
            proc = self.call("ask", sender, body="sync question", wait=True)
            ref, question = self.receive(receiver)
            self.assertEqual(question["from"], sender)
            self.call("reply", receiver, ref, body="answer")
            out, err = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, err)
            result = json.loads(out)
            self.assertEqual(result["mode"], "sync")
            self.call("close", sender, result["ticket"])
            self.assertEqual(self.call("status")["pending"], 0)
