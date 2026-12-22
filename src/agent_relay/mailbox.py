"""Durable request/reply state machine. Network I/O stays outside writer transactions."""

import hashlib
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager


class Error(Exception):
    """Only non-sensitive, user-facing diagnostics belong here."""


def now():
    return int(time.time_ns() // 1_000_000)


def ticket():
    return "ar_" + secrets.token_hex(16)


def identity():
    sid = os.getenv("CODEX_THREAD_ID", "")
    try:
        if str(uuid.UUID(sid)) == sid:
            return sid
    except ValueError:
        pass
    raise Error("Run in the originating Codex session")


def connect(file):
    db = sqlite3.connect(file, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA secure_delete=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS sessions(
      address TEXT PRIMARY KEY, sid TEXT UNIQUE NOT NULL, registered INTEGER NOT NULL,
      enabled INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS dot_subscription(
      slot INTEGER PRIMARY KEY CHECK(slot=1), sid TEXT NOT NULL,
      expires INTEGER NOT NULL, verified INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS jobs(
      id TEXT PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL,
      started INTEGER NOT NULL, closed INTEGER, wait_token TEXT, wait_until INTEGER);
    CREATE TABLE IF NOT EXISTS letters(
      job TEXT REFERENCES jobs ON DELETE CASCADE, phase TEXT CHECK(phase IN ('request','result')),
      target TEXT NOT NULL, body TEXT NOT NULL, ticket TEXT NOT NULL UNIQUE,
      queued INTEGER NOT NULL, state TEXT NOT NULL, due INTEGER, attempts INTEGER DEFAULT 0,
      generation INTEGER DEFAULT 0, accepted INTEGER, claimed INTEGER, offered INTEGER,
      PRIMARY KEY(job,phase));
    CREATE INDEX IF NOT EXISTS deadlines ON letters(due) WHERE due IS NOT NULL;
    CREATE TABLE IF NOT EXISTS events(
      id INTEGER PRIMARY KEY, job TEXT REFERENCES jobs ON DELETE CASCADE,
      phase TEXT, stage TEXT, at INTEGER, detail TEXT);
    CREATE INDEX IF NOT EXISTS history ON events(job,id);
    """)
    return db


@contextmanager
def write(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def record(db, job, phase, stage, at, detail=""):
    db.execute(
        "INSERT INTO events(job,phase,stage,at,detail) VALUES(?,?,?,?,?)",
        (job, phase, stage, at, detail),
    )


def setting(db, name):
    row = db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
    return row[0] if row else None


def set_flag(db, name, enabled):
    if enabled:
        db.execute("INSERT OR REPLACE INTO settings VALUES (?, '1')", (name,))
    else:
        db.execute("DELETE FROM settings WHERE name=?", (name,))


def active(db):
    if setting(db, "paused"):
        raise Error("Mailbox paused")


def dot_active(db, at=None):
    at = now() if at is None else at
    row = db.execute(
        "SELECT sid FROM dot_subscription WHERE slot=1 AND expires>?", (at,)
    ).fetchone()
    return row[0] if row and setting(db, "dot_name") else None


def default_to(db, role):
    value = setting(db, "default_" + role)
    if value is None:
        return None if role == "bot" else "bot"
    return value or None


def validate_route(db, role, dest):
    if role not in ("bot", "dot", "self") or role == dest or dest is None:
        raise Error("Specify a distinct enabled recipient with --to")
    if "dot" in (role, dest) and not setting(db, "dot_name"):
        raise Error("Dot is not configured")
    if dest not in ("bot", "dot"):
        if (
            role == "self"
            or not db.execute(
                "SELECT 1 FROM sessions WHERE enabled=1 AND address=?", (dest,)
            ).fetchone()
        ):
            raise Error("Specify an enabled Codex address, bot or dot")


def set_default(db, role, dest):
    with write(db):
        if role not in ("bot", "self", "dot"):
            raise Error("Unknown role")
        if dest != "none":
            validate_route(db, role, dest)
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES (?,?)",
            ("default_" + role, "" if dest == "none" else dest),
        )
    return {"sender": role, "default": default_to(db, role)}


def dot_runtime(db, mode):
    """Routing guard for installations where Dot exports a private UUIDv8 thread."""
    with write(db):
        if mode not in ("plain", "uuid8") or not setting(db, "dot_name"):
            raise Error("Configure Dot and choose plain or uuid8")
        if mode == "uuid8":
            if not dot_active(db):
                raise Error("Subscribe Dot first")
            if db.execute("SELECT 1 FROM sessions WHERE substr(sid,15,1)='8'").fetchone():
                raise Error("A local session already uses UUIDv8")
        set_flag(db, "dot_uuid8", mode == "uuid8")
    return {"dot_runtime": mode}


def dot_thread(db, sid):
    # UUID version is a routing hint only. The OS account is the trust boundary.
    if not setting(db, "dot_uuid8") or not setting(db, "dot_name"):
        return False
    try:
        u = uuid.UUID(sid)
    except ValueError:
        return False
    return str(u) == sid and u.version == 8


def actor(db, role, create=False):
    if role in ("bot", "dot"):
        if role == "dot" and not setting(db, "dot_name"):
            raise Error("Dot is not configured")
        sid = os.getenv("CODEX_THREAD_ID")
        if sid and (
            role != "dot"
            or not dot_thread(db, sid)
            or db.execute("SELECT 1 FROM sessions WHERE sid=?", (sid,)).fetchone()
        ):
            raise Error("Use self in Codex")
        return role, False
    if role != "self":
        raise Error("Unknown role")
    sid = identity()
    if dot_thread(db, sid):
        raise Error("This runtime is reserved for Dot")
    row = db.execute("SELECT * FROM sessions WHERE sid=?", (sid,)).fetchone()
    if row and row["enabled"]:
        return row["address"], False
    if row or not create:
        raise Error("Session disabled or not registered")
    digest = hashlib.sha256(sid.encode()).hexdigest()
    for n in (8, 12, 16, 24, 32):
        alias = "codex-" + digest[:n]
        if db.execute(
            "INSERT OR IGNORE INTO sessions(address,sid,registered) VALUES (?,?,?)",
            (alias, sid, now()),
        ).rowcount:
            return alias, True
    raise Error("Address collision")


def enable(db, on):
    with write(db):
        sid = identity()
        row = db.execute("SELECT address FROM sessions WHERE sid=?", (sid,)).fetchone()
        if not row:
            raise Error("No such session")
        if (
            not on
            and db.execute(
                "SELECT 1 FROM jobs WHERE closed IS NULL AND ? IN (sender,recipient)", (row[0],)
            ).fetchone()
        ):
            raise Error("Finish active jobs before disabling")
        db.execute("UPDATE sessions SET enabled=? WHERE sid=?", (int(on), sid))
        return {"address": row[0], "enabled": on}


def text_body(text):
    text = text.strip()
    if (
        not text
        or len(text.encode()) > 24000
        or any(ord(c) < 32 and c not in "\n\r\t" for c in text)
    ):
        raise Error("Expected 1 to 24000 bytes of UTF-8 text")
    return text


def put(db, job, phase, dest, text, at, due):
    ref = ticket()
    db.execute(
        """INSERT INTO letters(job,phase,target,body,ticket,queued,state,due)
                  VALUES(?,?,?,?,?,?,'ready',?)""",
        (job, phase, dest, text, ref, at, due),
    )
    record(db, job, phase, "queued", at)
    return ref


def ask(db, role, dest, text, waiter=None, *, limit=120):
    text = text_body(text)
    with write(db):
        active(db)
        who, created = actor(db, role, create=True)
        if dest is None:
            dest = default_to(db, role)
        validate_route(db, role, dest)
        if "bot" in (role, dest) and not setting(db, "paired"):
            raise Error("Pair a dedicated webhook first")
        if "dot" in (role, dest) and not dot_active(db):
            raise Error("Dot needs a live subscription for requests and replies")
        meta = {"from": who, "to": dest, "registered_now": created}
        old = db.execute(
            """SELECT j.id FROM jobs j JOIN letters l ON j.id=l.job
           WHERE j.sender=? AND j.recipient=? AND l.phase='request' AND l.body=? AND j.closed IS NULL""",
            (who, dest, text),
        ).fetchone()
        if old:
            return dict(meta, job=old[0], duplicate=True, mode="existing")
        at = now()
        if (
            db.execute("SELECT count(*) FROM jobs WHERE started>=?", (at - 3600000,)).fetchone()[0]
            >= limit
        ):
            raise Error("Hourly mailbox request limit reached")
        token, ms = waiter or (None, 0)
        if not 0 <= ms <= 30000 or (ms and not re.fullmatch("[a-f0-9]{16}", token or "")):
            raise Error("Invalid wait")
        job = secrets.token_hex(12)
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,NULL,?,?)", (job, who, dest, at, token, at + ms)
        )
        put(db, job, "request", dest, text, at, at)
        return dict(meta, job=job, mode="async")


def original(db, job):
    return db.execute(
        "SELECT body FROM letters WHERE job=? AND phase='request'", (job,)
    ).fetchone()[0]


def resolve(db, role, ref):
    active(db)
    who, _ = actor(db, role)
    row = db.execute(
        """SELECT l.*,j.sender,j.recipient,j.wait_until,j.wait_token FROM letters l
        JOIN jobs j ON l.job=j.id WHERE l.ticket=? AND l.target=? AND j.closed IS NULL""",
        (ref, who),
    ).fetchone()
    if not row:
        raise Error("Unusable ticket or wrong recipient")
    return row


def read(db, role, ref):
    with write(db):
        row = resolve(db, role, ref)
        if (
            row["state"] not in ("sending", "notified", "ready", "review")
            or not row["attempts"]
            or row["claimed"] is not None
        ):
            raise Error("Message unavailable or already claimed")
        at = now()
        db.execute(
            "UPDATE letters SET state='claimed',claimed=?,due=NULL WHERE ticket=?", (at, ref)
        )
        record(db, row["job"], row["phase"], "read", at, row["target"])
        out = {"job": row["job"], "type": row["phase"], "text": row["body"], "from": row["sender"]}
        if row["phase"] == "result":
            out.update({"from": row["recipient"], "original": original(db, row["job"])})
        return out


def reply(db, role, ref, text):
    text = text_body(text)
    with write(db):
        row = resolve(db, role, ref)
        if row["phase"] != "request" or row["state"] != "claimed":
            raise Error("Only a claimed request can receive one reply")
        at = now()
        db.execute("UPDATE letters SET state='done' WHERE ticket=?", (ref,))
        token = row["wait_token"] if row["wait_until"] > at else None
        put(db, row["job"], "result", row["sender"], text, at, row["wait_until"] if token else at)
    return {"job": row["job"], "replied": True}, token


def offer(db, role, job, token):
    with write(db):
        active(db)
        who, _ = actor(db, role)
        at = now()
        row = db.execute(
            """SELECT l.* FROM letters l JOIN jobs j ON j.id=l.job WHERE
            j.id=? AND j.wait_token=? AND j.wait_until>? AND j.sender=? AND l.phase='result'
            AND l.state='ready' AND l.attempts=0""",
            (job, token, at, who),
        ).fetchone()
        if not row:
            return None
        db.execute(
            "UPDATE letters SET state='sync',offered=?,due=? WHERE ticket=?",
            (at, at + 30000, row["ticket"]),
        )
        record(db, job, "result", "offered", at)
        return {
            "job": job,
            "type": "result",
            "mode": "sync",
            "ticket": row["ticket"],
            "original": original(db, job),
            "text": row["body"],
            "confirm_within_s": 30,
        }


def close(db, role, ref):
    with write(db):
        row = resolve(db, role, ref)
        at = now()
        sync = row["state"] == "sync" and row["due"] > at
        if row["phase"] != "result" or not (sync or row["state"] == "claimed"):
            raise Error("Await the result notification if the sync offer expired. Do not resend")
        if sync:
            record(db, row["job"], "result", "read", row["offered"], row["target"])
        db.execute(
            "UPDATE letters SET state='done',claimed=coalesce(claimed,offered),due=NULL WHERE ticket=?",
            (ref,),
        )
        db.execute("UPDATE jobs SET closed=? WHERE id=?", (at, row["job"]))
        record(db, row["job"], "result", "close", at, row["target"])
        return {"closed": True, "job": row["job"], "mode": "sync" if sync else "async"}
