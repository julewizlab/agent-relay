"""A datagram is just a hint. SQLite owns all work and deadlines."""

import fcntl
import secrets
import signal
import socket
from contextlib import contextmanager
from pathlib import Path

from . import mailbox as m
from . import transport

WINDOWS = (90, 180, 300)
BACKOFF = (3, 15, 60, 180, 600, 1800, 3600)
MAX_AGE = 86400000
SOCK = "wake.sock"


def ping(name=SOCK):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.setblocking(False)
            s.sendto(b"!", name)
        return True
    except OSError:
        return False


@contextmanager
def listen(name):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(name)
        try:
            yield s
        finally:
            Path(name).unlink(missing_ok=True)


def ask(db, role, dest, text, seconds, limit):
    if not 0 <= seconds <= 30:
        raise m.Error("Wait must be between 0 and 30 seconds")
    if not seconds:
        result = m.ask(db, role, dest, text, limit=limit)
        if not result.get("duplicate"):
            ping()
        return result
    token = secrets.token_hex(8)
    with listen("reply-" + token) as s:
        out = m.ask(db, role, dest, text, (token, seconds * 1000), limit=limit)
        if out.get("duplicate"):
            return out
        ping()
        s.settimeout(seconds)
        try:
            s.recv(1)
        except TimeoutError:
            return out
        sync = m.offer(db, role, out["job"], token)
        if sync:
            out.update(sync)
        return out


def review(db, row, ts, reason):
    db.execute("UPDATE letters SET state='review',due=NULL WHERE ticket=?", (row["ticket"],))
    m.record(db, row["job"], row["phase"], "review", ts, reason)


def retry_unclaimed(db, job):
    """One operator-authorized notification after the unclaimed windows elapsed."""
    with m.write(db):
        m.active(db)
        ts = m.now()
        row = db.execute(
            """SELECT l.* FROM letters l JOIN jobs j ON l.job=j.id
               WHERE l.job=? AND j.closed IS NULL AND l.state='review'
               AND l.claimed IS NULL AND l.accepted IS NOT NULL AND
               (SELECT detail FROM events WHERE job=l.job AND phase=l.phase
                AND stage='review' ORDER BY id DESC LIMIT 1)='unclaimed'""",
            (job,),
        ).fetchone()
        if not row or row["attempts"] >= len(BACKOFF) + 1 or ts - row["queued"] >= MAX_AGE:
            raise m.Error("Requires an unclaimed review within the delivery budget")
        if row["target"] == "dot" and not m.dot_active(db, ts):
            raise m.Error("Subscribe Dot first")
        db.execute(
            """UPDATE letters SET state='ready',ticket=?,accepted=NULL,due=?
               WHERE ticket=?""",
            (m.ticket(), ts, row["ticket"]),
        )
        m.record(db, job, row["phase"], "operator-retry", ts)
        return {"job": job, "phase": row["phase"], "queued": True}


def reserve(db):
    """Serialize leases and ticket rotation against read() and close()."""
    with m.write(db):
        if m.setting(db, "paused"):
            return
        ts = m.now()
        subscription = m.dot_active(db, ts)
        row = db.execute(
            """SELECT * FROM letters WHERE due<=? AND
               (target!='dot' OR ? IS NOT NULL OR queued<=?)
               ORDER BY due,queued,rowid LIMIT 1""",
            (ts, subscription, ts - MAX_AGE),
        ).fetchone()
        if not row:
            return
        if ts - row["queued"] >= MAX_AGE or row["attempts"] >= len(BACKOFF) + 1:
            review(db, row, ts, "budget")
            return False
        ref = row["ticket"]
        if row["state"] == "notified":
            if row["generation"] + 1 >= len(WINDOWS):
                review(db, row, ts, "unclaimed")
                return False
            ref = m.ticket()
            db.execute(
                "UPDATE letters SET ticket=?,generation=generation+1,accepted=NULL WHERE ticket=?",
                (ref, row["ticket"]),
            )
            m.record(db, row["job"], row["phase"], "renew", ts)
        elif row["state"] == "sync":
            # Never allow a late synchronous close to consume the subsequent receiver's claim.
            ref = m.ticket()
            db.execute("UPDATE letters SET ticket=? WHERE ticket=?", (ref, row["ticket"]))
            m.record(db, row["job"], row["phase"], "fallback", ts)
        elif row["state"] not in ("ready", "sending"):
            raise m.Error("Invalid pending state")
        sid = None
        if row["target"] not in ("bot", "dot"):
            enabled = db.execute(
                "SELECT sid FROM sessions WHERE address=? AND enabled=1", (row["target"],)
            ).fetchone()
            if not enabled:
                review(db, dict(row, ticket=ref), ts, "disabled")
                return False
            sid = enabled[0]
        db.execute(
            """UPDATE letters SET state='sending',attempts=attempts+1,due=? WHERE ticket=?""",
            (ts + 60000, ref),
        )
        m.record(db, row["job"], row["phase"], "attempt", ts, row["target"])
        # Give each new MCP event its own timestamp, stable through transport
        # retries. A renewed or delayed event may be much newer than the letter.
        event_at = ts
        if row["target"] == "dot" and row["attempts"]:
            event_at = db.execute(
                """SELECT at FROM events WHERE job=? AND phase=? AND stage='attempt'
                   AND id>coalesce((SELECT max(id) FROM events WHERE job=? AND phase=?
                       AND stage IN ('renew','operator-retry','fallback')),0)
                   ORDER BY id LIMIT 1""",
                (row["job"], row["phase"], row["job"], row["phase"]),
            ).fetchone()[0]
        # Transport only needs a reference, never the plaintext.
        return dict(
            ticket=ref,
            sid=sid,
            target=row["target"],
            event_at=event_at,
            subscription=subscription if row["target"] == "dot" else None,
            job=row["job"],
            phase=row["phase"],
        )


def finish(db, item, accepted, detail, retry=True):
    with m.write(db):
        ts = m.now()
        row = db.execute("SELECT * FROM letters WHERE ticket=?", (item["ticket"],)).fetchone()
        if not row:
            return
        m.record(db, row["job"], row["phase"], "accepted" if accepted else "error", ts, detail)
        # A fast recipient may already have claimed or completed this letter.
        if accepted:
            due = min(ts + 1000 * WINDOWS[row["generation"]], row["queued"] + MAX_AGE)
            db.execute(
                """UPDATE letters SET accepted=?, state=CASE WHEN state='sending' THEN 'notified' ELSE state END,
                due=CASE WHEN state='sending' THEN ? ELSE due END WHERE ticket=?""",
                (ts, due, row["ticket"]),
            )
        elif row["state"] == "sending":
            if detail == "dot-http-410" and item.get("subscription"):
                db.execute(
                    "UPDATE dot_subscription SET expires=0 WHERE sid=?", (item["subscription"],)
                )
            if retry and row["attempts"] <= len(BACKOFF):
                db.execute(
                    "UPDATE letters SET state='ready',due=? WHERE ticket=?",
                    (ts + 1000 * BACKOFF[row["attempts"] - 1], row["ticket"]),
                )
            else:
                review(db, row, ts, detail)


def step(db, cfg):
    item = reserve(db)
    if item is None:
        return False
    if item:
        try:
            outcome = transport.notify(cfg, item)
        except Exception as e:
            # Never record remote response bodies, credentials, stdout or argv.
            outcome = (False, type(e).__name__, True)
        finish(db, item, *outcome)
    return True


def next_due(db):
    return db.execute(
        """SELECT min(CASE WHEN target='dot' AND ? IS NULL
                      THEN max(due,queued+?) ELSE due END) FROM letters WHERE due IS NOT NULL""",
        (m.dot_active(db), MAX_AGE),
    ).fetchone()[0]


def serve(db, cfg):
    from .tunnel import Manager

    stop = False

    def terminate(*_):
        nonlocal stop
        stop = True
        ping()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    with open("service.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        Path(SOCK).unlink(missing_ok=True)
        with listen(SOCK) as listener, Manager(cfg) as tunnel:
            while not stop:
                tunnel.check(db)
                if step(db, cfg):
                    continue
                when = next_due(db)
                listener.settimeout(
                    20
                    if not when or m.setting(db, "paused")
                    else min(20, max(0.02, (when - m.now()) / 1000))
                )
                try:
                    listener.recv(1)
                except TimeoutError:
                    pass
