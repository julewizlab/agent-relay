"""Import address bindings only. Never attach the old mailbox as a writable database."""

import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from . import mailbox as m


def load(path):
    source = Path(path).expanduser().resolve(strict=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old:
        old.execute("PRAGMA trusted_schema=OFF")
        old.execute("PRAGMA query_only=ON")
        old.execute("BEGIN")
        tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Legacy deployments expose mailbox as a join of letters and signals.
        # Some read-only exports materialize that view as a plain table.
        mailbox = old.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name='mailbox'"
        ).fetchone()
        if "codex_bindings" in tables and mailbox:
            kind = "legacy"
            pending = "SELECT 1 FROM mailbox WHERE closed IS NULL"
            query = "SELECT alias,sid,enabled,registered FROM codex_bindings"
        elif {"sessions", "jobs", "letters"} <= tables:
            kind = "agent-relay"
            pending = "SELECT 1 FROM jobs WHERE closed IS NULL"
            query = "SELECT address,sid,enabled,registered FROM sessions"
        else:
            raise m.Error("Unrecognized source mailbox")
        if old.execute(pending).fetchone():
            raise m.Error("Drain the source mailbox before import")
        return kind, list(old.execute(query))


def import_sessions(db, source, apply=False):
    kind, rows = load(source)
    planned = []
    with m.write(db):
        if db.execute("SELECT 1 FROM jobs WHERE closed IS NULL").fetchone():
            raise m.Error("Drain the destination before import")
        names, ids = set(), set()
        for address, sid, enabled, registered in rows:
            if (
                not isinstance(address, str)
                or not re.fullmatch("codex-[a-z0-9][a-z0-9-]{0,31}", address)
                or not isinstance(sid, str)
                or not re.fullmatch("[a-f0-9-]{36}", sid)
                or str(uuid.UUID(sid)) != sid
                or enabled not in (0, 1)
                or type(registered) is not int
                or registered < 0
                or address in names
                or sid in ids
            ):
                raise m.Error("Invalid or repeated binding")
            if m.dot_thread(db, sid):
                raise m.Error("Binding conflicts with the configured Dot runtime")
            names.add(address)
            ids.add(sid)
            old = db.execute(
                "SELECT address,sid,enabled FROM sessions WHERE address=? OR sid=?", (address, sid)
            ).fetchall()
            if old:
                if len(old) != 1 or tuple(old[0]) != (address, sid, enabled):
                    raise m.Error("Conflicting binding or enabled state, no changes applied")
                continue
            planned.append({"address": address, "enabled": bool(enabled)})
            if apply:
                db.execute(
                    "INSERT INTO sessions(address,sid,enabled,registered) VALUES(?,?,?,?)",
                    (address, sid, enabled, registered),
                )
    return {
        "source": kind,
        "dry_run": not apply,
        "unchanged": len(rows) - len(planned),
        "bindings": planned,
        "added": len(planned) if apply else 0,
    }
