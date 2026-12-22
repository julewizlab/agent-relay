"""Supervise an optional private MCP tunnel independently of mailbox delivery."""

import http.client
import os
import re
import subprocess
import time
from pathlib import Path

from . import mailbox as m
from . import transport


def environment(cfg, pair):
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ}
    if cfg.get("proxy"):
        env.update(HTTPS_PROXY=f"http://127.0.0.1:{cfg['proxy']}", NO_PROXY="127.0.0.1,localhost")
    env["CONTROL_PLANE_TUNNEL_ID"], env["CONTROL_PLANE_API_KEY"] = pair
    return env


def command(cfg, mode):
    # Relative to the private prefix. A prefix with spaces never enters a shell command.
    return [
        cfg["tunnel_client"],
        mode,
        "--mcp.command",
        "./bin/agent-relay mcp",
        "--health.listen-addr",
        "127.0.0.1:0",
        "--mcp.oauth-discovery=disabled",
    ]


def configure(db, cfg, pair):
    if not cfg.get("tunnel_client") or not m.setting(db, "dot_name"):
        raise m.Error("Install with --dot-name and --tunnel-client first")
    if (
        not re.fullmatch("tunnel_[a-zA-Z0-9_-]{8,120}", pair[0])
        or not re.fullmatch("sk-[!-~]{13,4093}", pair[1])
        or "admin" in pair[1][:10].lower()
    ):
        raise m.Error("Expected a dedicated tunnel ID and restricted run key")
    check = subprocess.run(
        command(cfg, "doctor") + ["--explain"],
        cwd=cfg["prefix"],
        env=environment(cfg, pair),
        capture_output=True,
        stdin=subprocess.DEVNULL,
        check=False,
        timeout=65,
    )
    if check.returncode:
        raise m.Error("Tunnel preflight failed. Nothing saved")
    with m.write(db):
        if db.execute(
            "SELECT 1 FROM jobs WHERE closed IS NULL AND 'dot' IN (sender,recipient)"
        ).fetchone():
            raise m.Error("Finish Dot jobs before changing its tunnel")
        transport.private(cfg, "tunnel", "store", list(pair))
        m.set_flag(db, "tunnel_paired", True)
    return {"tunnel_paired": True, "restart_required": True}


def health_path(cfg):
    return Path(cfg["prefix"]) / "state" / "tunnel.health"


def ready(cfg):
    try:
        url = health_path(cfg).read_text().strip().rstrip("/")
        if not re.fullmatch("http://127[.]0[.]0[.]1:[0-9]{1,5}", url):
            return False
        connection = http.client.HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=2)
        try:
            connection.request("GET", "/readyz")
            return connection.getresponse().status == 200
        finally:
            connection.close()
    except (ValueError, OSError, http.client.HTTPException):
        return False


class Manager:
    def __init__(self, cfg):
        self.cfg = cfg
        self.child = None
        self.next = 0
        self.failed = 0

    def __enter__(self):
        return self

    def stop(self):
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait(timeout=5)
            self.child = None
        if self.cfg.get("tunnel_client"):
            health_path(self.cfg).unlink(missing_ok=True)

    def __exit__(self, *_):
        self.stop()

    def check(self, db):
        cfg = self.cfg
        if not cfg.get("tunnel_client") or time.monotonic() < self.next:
            return
        self.next = time.monotonic() + 30
        try:
            if self.child is not None and self.child.poll() is None:
                self.failed = 0 if ready(cfg) else self.failed + 1
                if self.failed < 4:
                    return
            self.stop()
            if not m.setting(db, "tunnel_paired"):
                return
            pair = transport.private(cfg, "tunnel", "load")
            if not pair:
                return
            self.child = subprocess.Popen(
                command(cfg, "run") + ["--health.url-file", str(health_path(cfg))],
                env=environment(cfg, pair),
                cwd=cfg["prefix"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.failed = 0
        except (OSError, subprocess.SubprocessError, ValueError, m.Error):
            # A locked Keychain or missing client must not interrupt unrelated routes.
            return
