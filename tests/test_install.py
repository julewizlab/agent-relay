import json
import platform
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import install
from agent_relay import mailbox as m


class SetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.exe = self.base / "test-cli"
        self.exe.write_text("#!/bin/sh\necho --thread --resume --message\n")
        self.exe.chmod(0o700)
        self.prefix = self.base / "新 安装"
        self.env = {"HOME": str(self.base), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}

    def call(self, action, *args, ok=True):
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(install.HERE / "install.py"),
                action,
                "--prefix",
                str(self.prefix),
                "--room",
                "sample",
                "--codex",
                str(self.exe),
                "--no-start",
                *args,
            ],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=35,
            check=False,
        )
        self.assertEqual(p.returncode, 0 if ok else 1, p.stderr)
        return p

    def test_codex_capability_check(self):
        self.exe.write_text("#!/bin/sh\necho old\n")
        with self.assertRaises(m.Error):
            install.find_codex(self.exe)

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_existing_directory_refused(self):
        self.prefix.mkdir()
        self.call("install", ok=False)
        self.assertFalse(list(self.prefix.iterdir()))

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_occupied_skill_refused(self):
        path = self.base / ".codex/skills/agent-relay-sample"
        path.mkdir(parents=True)
        self.call("install", ok=False)
        self.assertFalse(list(path.iterdir()))

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_move_skill_stays_owned_after_upgrade(self):
        self.call("install", "--skill-root", str(self.base / "stage"))
        old = self.base / "stage/agent-relay-sample"
        new = self.base / ".codex/skills/agent-relay-sample"
        original = (old / "SKILL.md").read_bytes()
        new.mkdir(parents=True)
        self.call("move-skill", ok=False)
        new.rmdir()
        self.assertTrue(json.loads(self.call("move-skill").stdout)["moved"])
        self.assertFalse(old.exists())
        self.assertEqual((new / "SKILL.md").read_bytes(), original)
        self.assertFalse(json.loads(self.call("move-skill").stdout)["moved"])
        self.call("upgrade")
        self.assertEqual(json.loads((self.prefix / "settings.json").read_text())["skill"], str(new))
        self.call("move-skill", "--skill-root", str(old.parent))
        self.assertFalse(new.exists())
        self.call("uninstall")
        self.assertFalse(old.exists())

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_install_upgrade_uninstall(self):
        self.call("install")
        cfg = json.loads((self.prefix / "settings.json").read_text())
        skill = Path(cfg["skill"]) / "SKILL.md"
        self.assertIn(str(self.prefix / "bin/agent-relay"), skill.read_text())
        self.assertFalse(self.prefix.stat().st_mode & 0o077)
        dbfile = self.prefix / "state/mailbox.sqlite3"
        with closing(m.connect(dbfile)) as db:
            m.set_flag(db, "paused", True)
        self.call("upgrade")
        with closing(m.connect(dbfile)) as db:
            self.assertTrue(m.setting(db, "paused"))
        self.assertEqual(json.loads((self.prefix / "settings.json").read_text())["id"], cfg["id"])
        self.call("uninstall")
        self.assertFalse(skill.exists())
        self.assertFalse(Path(cfg["plist"]).exists())
        self.assertTrue(dbfile.exists())
        self.assertFalse((self.prefix / "bin/agent-relay").exists())

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_bad_room(self):
        self.call("install", "--room", "bad/../../scope", ok=False)
        self.assertFalse(self.prefix.exists())

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_private_helper_refuses_invalid_namespace(self):
        (self.prefix / "bin").mkdir(parents=True)
        install.build_helper(self.prefix)
        p = subprocess.run(
            [str(self.prefix / "bin/vault"), "load", "invalid"], capture_output=True, check=False
        )
        self.assertEqual(p.returncode, 2)
        self.assertFalse(p.stdout)

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_upgrade_enable_dot_and_keep_address(self):
        self.call("install")
        config = json.loads((self.prefix / "settings.json").read_text())
        account = config["id"]
        self.assertIsNone(config["dot_name"])
        with closing(m.connect(self.prefix / "state/mailbox.sqlite3")) as db:
            db.execute(
                "INSERT INTO sessions VALUES('codex-a','00000000-0000-4000-8000-000000000000',100,1)"
            )
        self.call("upgrade", "--dot-name", "My Dot", "--tunnel-client", str(self.exe))
        cmd = [str(self.prefix / "bin/agent-relay")]

        def cli(*args, body=""):
            return subprocess.check_output(
                cmd + list(args), input=body, text=True, timeout=6, env=self.env
            )

        cli("set-default", "bot", "dot")
        self.call("upgrade")
        cfg = json.loads((self.prefix / "settings.json").read_text())
        self.assertEqual(cfg["id"], account)
        self.assertEqual(cfg["tunnel_client"], str(self.exe))
        routes = json.loads(cli("routes"))
        self.assertEqual(routes["names"]["dot"], "My Dot")
        self.assertEqual(routes["default_to"]["bot"], "dot")
        self.assertEqual(routes["sessions"], ["codex-a"])
        for text in [
            cli("routine"),
            cli("dot-routine"),
            (Path(cfg["skill"]) / "SKILL.md").read_text(),
        ]:
            self.assertNotRegex(text, r"@[A-Z_]+@")
            self.assertIn("My Dot", text)
            self.assertIn(str(self.prefix / "bin/agent-relay"), text)
        self.assertIn("read dot T", cli("dot-routine"))
        reply = cli(
            "mcp", body=json.dumps({"id": 1, "jsonrpc": "2.0", "method": "events/list"}) + "\n"
        )
        self.assertEqual(json.loads(reply)["result"]["events"][0]["name"], "relay.inbox_ready")
        self.call("uninstall")
        self.assertFalse((self.prefix / "dot-routine.txt").exists())

    @unittest.skipUnless(platform.system() == "Darwin", "macOS installer")
    def test_bad_dot_config_refused_before_install(self):
        for args in [
            ("--dot-name", "a\nb"),
            ("--dot-name", "Grok Bot"),
            ("--tunnel-client", str(self.exe)),
        ]:
            self.call("install", *args, ok=False)
            self.assertFalse(self.prefix.exists())
