#!/usr/bin/env python3
"""Install an isolated release directly from a source checkout. No pip or network."""

import argparse
import hashlib
import json
import os
import platform
import plistlib
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "src" / "agent_relay"
FILES = (
    "__init__.py",
    "entry.py",
    "mailbox.py",
    "dispatch.py",
    "transport.py",
    "pairing.py",
    "dot_events.py",
    "migration.py",
    "tunnel.py",
    "cli.py",
)
sys.path.insert(0, str(HERE / "src"))
from agent_relay import __version__, cli  # noqa: E402
from agent_relay import mailbox as m  # noqa: E402


def check(condition, msg):
    if not condition:
        raise m.Error(msg)


def args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("install", "upgrade", "move-skill", "uninstall"))
    p.add_argument("--prefix", type=Path, default=Path.home() / ".local/share/agent-relay")
    p.add_argument("--dot-name", help="Enable this named Codex Dot and its MCP Events endpoint")
    p.add_argument(
        "--tunnel-client", type=Path, help="Optional managed OpenAI tunnel-client binary"
    )
    p.add_argument("--room", help="Lowercase event namespace, random by default")
    p.add_argument("--name", default="Grok Bot", help="Your bot's display name")
    p.add_argument(
        "--skill-root",
        type=Path,
        default=Path(os.getenv("CODEX_HOME", str(Path.home() / ".codex"))) / "skills",
    )
    p.add_argument("--codex", type=Path, help="Executable with queue --thread and --resume")
    p.add_argument(
        "--codex-home", type=Path, help="Optional existing Codex account directory for the worker"
    )
    p.add_argument("--proxy-port", type=int, help="Optional HTTP CONNECT proxy on 127.0.0.1")
    p.add_argument("--hourly-limit", type=int, default=120)
    p.add_argument("--no-start", action="store_true")
    p.add_argument(
        "--purge", action="store_true", help="Remove completed mailbox and pairing at uninstall"
    )
    return p.parse_args()


def put(path, data, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(not path.is_symlink(), "Unexpected symbolic link")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data if isinstance(data, bytes) else data.encode())
        os.fchmod(out.fileno(), mode)
    os.replace(out.name, path)


def find_codex(override):
    choices = (
        [override]
        if override
        else [
            shutil.which("codex"),
            Path.home() / ".local/bin/codex",
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
        ]
    )
    for path in choices:
        if not path or not Path(path).is_file() or not os.access(path, os.X_OK):
            continue
        cmd = str(Path(path).absolute())
        result = subprocess.run(
            [cmd, "queue", "--help"], capture_output=True, check=False, timeout=10
        )
        if result.returncode == 0 and all(
            x in result.stdout for x in (b"--thread", b"--message", b"--resume")
        ):
            return cmd
    raise m.Error("Install a Codex CLI with queue --resume or use --codex PATH")


def dot_config(a, cfg):
    name = a.dot_name if a.dot_name is not None else cfg.get("dot_name")
    client = cfg.get("tunnel_client")
    if name is not None:
        check(re.fullmatch(r"[\w .·-]{1,50}", name) and name.strip(), "Invalid Dot name")
        check(
            name.strip().casefold() != cfg["name"].strip().casefold(), "Use distinct display names"
        )
    if a.tunnel_client:
        path = a.tunnel_client.expanduser().resolve()
        check(
            name and path.is_file() and os.access(path, os.X_OK),
            "Supply --dot-name and an executable tunnel-client",
        )
        client = str(path)
    cfg.update(dot_name=name, tunnel_client=client)


def new_config(a, root):
    room = a.room or "room-" + secrets.token_hex(6)
    check(re.fullmatch("[a-z][a-z0-9-]{2,31}", room), "Invalid room")
    check(re.fullmatch(r"[\w .·-]{1,50}", a.name) and a.name.strip(), "Invalid bot name")
    check(a.proxy_port is None or 1 <= a.proxy_port <= 65535, "Invalid proxy port")
    check(1 <= a.hourly_limit <= 500, "Invalid hourly limit")
    check(not root.exists(), "Use a new prefix, or upgrade an existing installation")
    uid = secrets.token_hex(16)
    label = "local.agent-relay." + uid
    skill = a.skill_root.expanduser().resolve() / ("agent-relay-" + room)
    plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    check(not skill.exists() and not plist.exists(), "Skill or LaunchAgent occupied")
    return dict(
        id=uid,
        label=label,
        room=room,
        skill=str(skill),
        plist=str(plist),
        prefix=str(root),
        proxy=a.proxy_port,
        codex=find_codex(a.codex),
        name=a.name,
        hourly_limit=a.hourly_limit,
        codex_home=str(a.codex_home.expanduser().resolve()) if a.codex_home else None,
    )


def read_config(root):
    cfg = json.loads((root / "settings.json").read_text())
    ident = cfg["id"]
    check(
        re.fullmatch("[a-f0-9]{32}", ident)
        and cfg["prefix"] == str(root)
        and cfg["label"] == "local.agent-relay." + ident,
        "Unrecognized installation",
    )
    check(
        Path(cfg["plist"]) == Path.home() / "Library/LaunchAgents" / (cfg["label"] + ".plist"),
        "Use the original install user's HOME",
    )
    skill = Path(cfg["skill"])
    check(
        skill.name == "agent-relay-" + cfg["room"] and not skill.is_symlink(),
        "Unexpected skill path",
    )
    if skill.exists():
        check((skill / ".owner").read_text() == ident, "Skill belongs to a different installation")
    if Path(cfg["plist"]).exists():
        pl = plistlib.loads(Path(cfg["plist"]).read_bytes())
        check(
            pl.get("Label") == cfg["label"]
            and pl.get("ProgramArguments") == [str(root / "bin/agent-relay"), "serve"],
            "LaunchAgent belongs to another installation",
        )
    return cfg


def move_skill(cfg, root, skill_root):
    """Move just this installation's generated skill between staging and the user."""
    old = Path(cfg["skill"])
    target = skill_root.expanduser().resolve() / old.name
    check(old.is_dir() and (old / "SKILL.md").is_file(), "Missing installed skill")
    check(
        {p.name for p in old.iterdir()} == {".owner", "SKILL.md"}
        and all(p.is_file() and not p.is_symlink() for p in old.iterdir()),
        "Move only an unmodified skill directory",
    )
    if target != old:
        check(old not in target.parents, "Choose a separate skills directory")
        check(not target.exists() and not target.is_symlink(), "Skill destination occupied")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        check(old.stat().st_dev == target.parent.stat().st_dev, "Use the same volume")
        old.rename(target)
        try:
            updated = dict(cfg, skill=str(target))
            put(root / "settings.json", json.dumps(updated, indent=2, ensure_ascii=False))
        except BaseException:
            target.rename(old)
            raise
    print(json.dumps({"skill": str(target), "moved": old != target}, ensure_ascii=False))


def build_helper(root):
    exe = root / "bin/vault"
    if exe.exists():
        return
    subprocess.run(
        [
            "/usr/bin/xcrun",
            "clang",
            "-O2",
            "-Wno-deprecated-declarations",
            "-framework",
            "Security",
            "-framework",
            "CoreFoundation",
            str(SRC / "vault.c"),
            "-o",
            str(exe),
        ],
        check=True,
    )
    exe.chmod(0o700)


def deploy(cfg, root):
    exe = root / "bin/agent-relay"
    command = shlex.quote(str(exe))
    lib = root / "lib/agent_relay"
    for f in FILES:
        put(lib / f, (SRC / f).read_bytes())
    run = [sys.executable, "-I", "-S", "-B", str(lib / "entry.py")]
    put(exe, "#!/bin/sh\nexec " + shlex.join(run) + ' "$@"\n', 0o700)
    skill = Path(cfg["skill"])
    put(skill / ".owner", cfg["id"])
    templates = [("SKILL.md", skill / "SKILL.md"), ("routine.txt", root / "routine.txt")]
    dot = cfg.get("dot_name")
    if dot:
        templates.append(("dot-routine.txt", root / "dot-routine.txt"))
        with closing(m.connect(root / "state/mailbox.sqlite3")) as db:
            with m.write(db):
                db.execute("INSERT OR REPLACE INTO settings VALUES ('dot_name',?)", (dot,))
    for kind, dest in templates:
        text = (HERE / "templates" / (kind + ".in")).read_text()
        for name, value in {
            "SKILL": skill.name,
            "NAME": cfg["name"],
            "DOT": dot or "",
            "CONTACT": (cfg["name"] + " or " + dot) if dot else cfg["name"],
            "TARGET": ("For " + dot + " use `--to dot`. For " + cfg["name"] + " use `--to bot`. ")
            if dot
            else "",
            "DOT_ROUTE": ("For " + dot + " use @CLI@ ask bot --to dot. ") if dot else "",
            "ROOM": cfg["room"],
            "CLI": command,
        }.items():
            text = text.replace("@" + name + "@", value)
        put(dest, text)
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}
    if cfg.get("codex_home"):
        env["CODEX_HOME"] = cfg["codex_home"]
    cfg["version"] = __version__
    cfg["vault_source"] = hashlib.sha256((SRC / "vault.c").read_bytes()).hexdigest()
    put(root / "settings.json", json.dumps(cfg, indent=2, ensure_ascii=False))
    put(
        Path(cfg["plist"]),
        plistlib.dumps(
            dict(
                Label=cfg["label"],
                ProgramArguments=[str(exe), "serve"],
                EnvironmentVariables=env,
                WorkingDirectory=str(root),
                KeepAlive=True,
                RunAtLoad=True,
                ThrottleInterval=10,
                Umask=0o077,
                StandardErrorPath=str(root / "state/service.log"),
            )
        ),
    )


def uninstall(cfg, root, purge):
    if purge and (root / "state/mailbox.sqlite3").exists():
        with closing(m.connect(root / "state/mailbox.sqlite3")) as db:
            check(
                not db.execute("SELECT 1 FROM jobs WHERE closed IS NULL").fetchone(),
                "Cannot purge while jobs remain open",
            )
    cli.service(cfg, "stop")
    if purge:
        if cfg.get("dot_name"):
            for slot in ("subscription", "tunnel"):
                cli.transport.private(cfg, slot, "delete")
        cli.transport.vault(cfg, "delete")
    skill = Path(cfg["skill"])
    for file in (Path(cfg["plist"]), skill / "SKILL.md", skill / ".owner"):
        file.unlink(missing_ok=True)
    if skill.exists() and not any(skill.iterdir()):
        skill.rmdir()
    for f in [
        *("lib/agent_relay/" + f for f in FILES),
        "bin/agent-relay",
        "routine.txt",
        "dot-routine.txt",
    ]:
        (root / f).unlink(missing_ok=True)
    if purge:
        for f in (
            "state/mailbox.sqlite3",
            "state/mailbox.sqlite3-wal",
            "state/mailbox.sqlite3-shm",
            "state/service.log",
            "state/tunnel.health",
            "state/service.lock",
            "state/wake.sock",
            "settings.json",
            "bin/vault",
        ):
            (root / f).unlink(missing_ok=True)
    for sub in ("lib/agent_relay", "lib", "bin", "state", ""):
        d = root / sub
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    print(json.dumps({"uninstalled": True, "retained_private_state": not purge}))


def run(a):
    os.umask(0o077)
    check(
        platform.system() == "Darwin" and sys.version_info >= (3, 11),
        "Requires macOS and Python 3.11+",
    )
    check(not a.prefix.is_symlink(), "Use a private, non-symlink prefix")
    root = a.prefix.expanduser().resolve()
    check(not any(ord(c) < 32 or c in "`" for c in str(root)), "Unsupported path")
    if a.action == "install":
        cfg = new_config(a, root)
        dot_config(a, cfg)
        root.mkdir(mode=0o700, parents=True)
        (root / "bin").mkdir()
        (root / "state").mkdir()
        try:
            build_helper(root)
        except BaseException:
            (root / "bin/vault").unlink(missing_ok=True)
            (root / "bin").rmdir()
            (root / "state").rmdir()
            root.rmdir()
            raise
    else:
        cfg = read_config(root)
        if a.action == "move-skill":
            return move_skill(cfg, root, a.skill_root)
        if a.action == "uninstall":
            return uninstall(cfg, root, a.purge)
        check(
            hashlib.sha256((SRC / "vault.c").read_bytes()).hexdigest() == cfg["vault_source"],
            "Keychain helper changed. See migration instructions before replacing it",
        )
        dot_config(a, cfg)
        cfg["codex"] = find_codex(a.codex or cfg["codex"])
        cli.service(cfg, "stop")
    deploy(cfg, root)
    if not a.no_start:
        cli.service(cfg, "start")
    print(
        json.dumps(
            {
                "installed": __version__,
                "room": cfg["room"],
                "skill": cfg["skill"],
                "command": str(root / "bin/agent-relay"),
                "started": not a.no_start,
            }
        )
    )


if __name__ == "__main__":
    try:
        run(args())
    except (m.Error, OSError, ValueError, KeyError, subprocess.SubprocessError, sqlite3.Error) as e:
        sys.exit(str(e) if isinstance(e, m.Error) else type(e).__name__)
