"""Installed CLI. The installation's root, not the current project, selects the mailbox."""

import argparse
import getpass
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from . import __version__, dispatch, dot_events, migration, pairing, transport, tunnel
from . import mailbox as m


def arguments():
    ap = argparse.ArgumentParser(prog="agent-relay")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for command in (
        "serve",
        "status",
        "doctor",
        "sessions",
        "pause",
        "resume",
        "enable",
        "disable",
        "routine",
        "dot-routine",
        "mcp",
        "routes",
        "clear-dot-binding",
        "start",
        "stop",
        "restart",
    ):
        sub.add_parser(command)
    sub.add_parser("pair").add_argument("--form", action="store_true", help="One-use loopback form")
    sub.add_parser("dot-runtime").add_argument("mode", choices=("plain", "uuid8"))
    sub.add_parser("retry-unclaimed").add_argument("job")
    sub.add_parser("pair-tunnel").add_argument("--form", action="store_true")
    target = sub.add_parser("set-default", help="Change the target for future requests only")
    target.add_argument("role", choices=("self", "bot", "dot"))
    target.add_argument("target", help="bot, dot, enabled session address or none")
    migrate = sub.add_parser(
        "import-sessions", help="Preview a read-only import from a drained mailbox"
    )
    migrate.add_argument("source", type=lambda path: Path(path).expanduser().resolve())
    migrate.add_argument("--apply", action="store_true")
    ask = sub.add_parser("ask", help="Read a request from stdin")
    ask.add_argument("role", choices=("self", "bot", "dot"))
    ask.add_argument("--to", help="Override the configured recipient")
    wait = ask.add_mutually_exclusive_group()
    wait.add_argument("--async", action="store_const", const=0, dest="wait")
    wait.add_argument("--wait", type=int, choices=range(31), dest="wait")
    ask.set_defaults(wait=30)
    for name in ("read", "reply", "close"):
        p = sub.add_parser(name)
        p.add_argument("role", choices=("self", "bot", "dot"))
        p.add_argument("ticket")
    sub.add_parser("history").add_argument("--job")
    purge = sub.add_parser("prune")
    purge.add_argument("--older-than-days", type=int, required=True)
    return ap.parse_args()


def service(cfg, mode):
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{cfg['label']}"

    def ctl(*args):
        return subprocess.run(
            ["/bin/launchctl", *args], capture_output=True, check=False, timeout=30
        ).returncode

    loaded = not ctl("print", target)
    if mode in ("stop", "restart") and loaded:
        if ctl("bootout", target):
            raise m.Error("Could not unload this LaunchAgent")
        deadline = time.monotonic() + 25
        while not ctl("print", target):
            if time.monotonic() > deadline:
                raise m.Error("Timed out waiting for this LaunchAgent to exit")
            time.sleep(0.1)
        loaded = False
    if mode != "stop" and not loaded:
        for delay in (0, 0.15, 0.4, 1, 2):
            time.sleep(delay)
            if not ctl("bootstrap", domain, cfg["plist"]):
                break
        else:
            raise m.Error("Could not start this LaunchAgent. Check login and the plist")
    if mode != "stop":
        # launchctl bootstrap returns before the service has bound its socket.
        # Enter the working directory to avoid macOS's short AF_UNIX path limit.
        before = Path.cwd()
        try:
            os.chdir(Path(cfg["prefix"]) / "state")
            deadline = time.monotonic() + 15
            while not dispatch.ping():
                if time.monotonic() > deadline:
                    raise m.Error("LaunchAgent loaded but the mailbox worker did not become ready")
                time.sleep(0.08)
        finally:
            os.chdir(before)
    return {"service": cfg["label"], "action": mode}


def dot_expiry(db):
    row = dot_events.current(db)
    return dot_events.iso(row["expires"]) if row and row["expires"] else None


def routes(db, cfg):
    roles = ["bot", "self"]
    if m.setting(db, "dot_name"):
        roles.append("dot")
    return {
        "names": {"bot": cfg["name"], "dot": m.setting(db, "dot_name")},
        "default_to": {role: m.default_to(db, role) for role in roles},
        "sessions": [
            row[0]
            for row in db.execute("SELECT address FROM sessions WHERE enabled=1 ORDER BY address")
        ],
    }


def status(db, cfg):
    rows = db.execute("SELECT state,count(*) FROM letters GROUP BY state").fetchall()
    return dict(
        version=__version__,
        room=cfg["room"],
        dot_runtime="uuid8" if m.setting(db, "dot_uuid8") else "plain",
        dot_enabled=bool(m.setting(db, "dot_name")),
        dot_subscribed=bool(m.dot_active(db)),
        dot_refresh_before=dot_expiry(db),
        paused=bool(m.setting(db, "paused")),
        paired=bool(m.setting(db, "paired")),
        worker=dispatch.ping(),
        sessions=db.execute("SELECT count(*) FROM sessions WHERE enabled=1").fetchone()[0],
        pending=db.execute("SELECT count(*) FROM jobs WHERE closed IS NULL").fetchone()[0],
        states=dict(rows),
        renewals=db.execute("SELECT count(*) FROM events WHERE stage='renew'").fetchone()[0],
        resume_warnings=db.execute(
            "SELECT count(*) FROM events WHERE detail='queue-resume-warning'"
        ).fetchone()[0],
    )


def doctor(db, cfg):
    out = status(db, cfg)
    try:
        cli = subprocess.run(
            [cfg["codex"], "queue", "--help"], capture_output=True, check=False, timeout=8
        )
        out["codex_queue"] = cli.returncode == 0 and b"--resume" in cli.stdout
    except (OSError, subprocess.TimeoutExpired):
        out["codex_queue"] = False
    try:
        out["keychain"] = bool(transport.vault(cfg, "load"))
    except m.Error:
        out["keychain"] = False
    out["db_ok"] = (
        db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        and not db.execute("PRAGMA foreign_key_check").fetchone()
    )
    out["skill"] = (Path(cfg["skill"]) / "SKILL.md").is_file()
    out["ready"] = (
        all(out[k] for k in ("worker", "paired", "codex_queue", "keychain", "db_ok", "skill"))
        and not out["paused"]
    )
    if out["dot_enabled"]:
        managed = bool(cfg.get("tunnel_client"))
        out["tunnel"] = ("ready" if tunnel.ready(cfg) else "offline") if managed else "external"
        try:
            sub = transport.private(cfg, "subscription", "load")
            out["dot_keychain"] = bool(
                sub and sub.get("sid") == m.dot_active(db) and sub["expires"] > m.now()
            )
        except (m.Error, OSError, ValueError, subprocess.SubprocessError):
            out["dot_keychain"] = False
        out["dot_ready"] = (
            out["dot_subscribed"] and out["dot_keychain"] and out["tunnel"] != "offline"
        )
        out["ready"] = out["ready"] and out["dot_ready"]
    out["live_delivery_tested"] = False
    return out


def body():
    if sys.stdin.isatty():
        raise m.Error("Pass text through standard input")
    return sys.stdin.buffer.read(24001).decode("utf-8")


def bot_busy(db):
    return db.execute(
        "SELECT 1 FROM jobs WHERE closed IS NULL AND 'bot' IN (sender, recipient) LIMIT 1"
    ).fetchone()


def handle(db, cfg, a):
    cmd = a.cmd
    if cmd in ("start", "stop", "restart"):
        return service(cfg, cmd)
    if cmd == "status":
        return status(db, cfg)
    if cmd == "doctor":
        return doctor(db, cfg)
    if cmd == "routes":
        return routes(db, cfg)
    if cmd == "dot-runtime":
        return m.dot_runtime(db, a.mode)
    if cmd == "retry-unclaimed":
        out = dispatch.retry_unclaimed(db, a.job)
        dispatch.ping()
        return out
    if cmd == "set-default":
        return m.set_default(db, a.role, a.target)
    if cmd == "import-sessions":
        return migration.import_sessions(db, a.source, a.apply)
    if cmd == "mcp":
        if not m.setting(db, "dot_name"):
            raise m.Error("Dot is not configured")
        return dot_events.stdio(db, cfg)
    if cmd == "clear-dot-binding":
        return dot_events.retire(db, cfg)
    if cmd == "pair-tunnel":
        if not cfg.get("tunnel_client"):
            raise m.Error("Install with --dot-name and --tunnel-client first")
        if a.form:
            pair = pairing.local_pair("Agent Relay · " + cfg["room"], tunnel=True)
        elif sys.stdin.isatty():
            pair = (
                getpass.getpass("Tunnel ID: ").strip(),
                getpass.getpass("Tunnel run key: ").strip(),
            )
        else:
            raise m.Error("Pair interactively or use --form")
        return tunnel.configure(db, cfg, pair)
    if cmd == "pair":
        if bot_busy(db):
            raise m.Error("Finish active bot jobs before pairing")
        if a.form:
            url, key = pairing.local_pair("Agent Relay · " + cfg["room"])
        elif sys.stdin.isatty():
            url, key = (
                getpass.getpass("Webhook URL: ").strip(),
                getpass.getpass("Webhook key: ").strip(),
            )
        else:
            raise m.Error("Pair interactively or use --form")
        with m.write(db):
            if bot_busy(db):
                raise m.Error("Finish active bot jobs before pairing")
            transport.configure(cfg, url, key)
            m.set_flag(db, "paired", True)
        return {"paired": True, "room": cfg["room"]}
    if cmd == "serve":
        return dispatch.serve(db, cfg)
    if cmd in ("pause", "resume"):
        with m.write(db):
            m.set_flag(db, "paused", cmd == "pause")
        dispatch.ping()
        return status(db, cfg)
    if cmd in ("enable", "disable"):
        return m.enable(db, cmd == "enable")
    if cmd == "sessions":
        return [
            dict(row)
            for row in db.execute(
                "SELECT address,enabled,registered FROM sessions ORDER BY registered"
            )
        ]
    if cmd == "history":
        return [
            dict(row)
            for row in db.execute(
                """SELECT job,phase,stage,at,detail FROM events
           WHERE ? IS NULL OR job=? ORDER BY id""",
                (a.job, a.job),
            )
        ]
    if cmd == "prune":
        if a.older_than_days < 1:
            raise m.Error("Retention minimum is one day")
        with m.write(db):
            deleted = db.execute(
                "DELETE FROM jobs WHERE closed<?", (m.now() - a.older_than_days * 86400000,)
            ).rowcount
            return {"removed": deleted}
    if cmd == "ask":
        return dispatch.ask(db, a.role, a.to, body(), a.wait, cfg["hourly_limit"])
    if cmd == "read":
        return m.read(db, a.role, a.ticket)
    if cmd == "reply":
        result, token = m.reply(db, a.role, a.ticket, body())
        if token and re.fullmatch("[a-f0-9]{16}", token):
            dispatch.ping("reply-" + token)
        dispatch.ping()
        return result
    if cmd == "close":
        return m.close(db, a.role, a.ticket)
    raise m.Error("Unknown command")


def main(root):
    os.umask(0o077)
    try:
        cfg = json.loads((root / "settings.json").read_text())
        if cfg["prefix"] != str(root):
            raise m.Error("Installation moved. Reinstall into a new prefix")
        args = arguments()
        if args.cmd in ("routine", "dot-routine"):
            if args.cmd == "dot-routine" and not cfg.get("dot_name"):
                raise m.Error("Dot is not configured")
            print((root / (args.cmd + ".txt")).read_text())
            return 0
        # Short, relative AF_UNIX names work even below long or non-ASCII home directories.
        os.chdir(root / "state")
        with closing(m.connect("mailbox.sqlite3")) as db:
            out = handle(db, cfg, args)
        if out is not None:
            print(json.dumps(out, ensure_ascii=False))
        return int(args.cmd == "doctor" and not out["ready"])
    except (m.Error, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as e:
        print(str(e) if isinstance(e, m.Error) else type(e).__name__, file=sys.stderr)
        return 1
