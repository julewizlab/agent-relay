"""One private MCP Events subscription per installation. No mailbox tools over MCP."""

import base64
import hashlib
import hmac
import http.client
import json
import re
import secrets
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

from . import __version__, transport
from . import mailbox as m

EVENT = "relay.inbox_ready"
CAPS = {"events": {}, "tools": {"listChanged": False}}
INFO = {"name": "agent-relay", "version": __version__}
MAX_TTL = 30 * 86400000
ROTATION = 300000
VERIFY_CACHE = 60000
MAX_INPUT = 262144


def iso(at):
    return (
        datetime.fromtimestamp(at / 1000, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def encode(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()


def callback(url):
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]{1,4096}", url) or "\\" in url:
        raise m.Error("Invalid callback")
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or u.fragment
        or not re.fullmatch(r"(?:[a-z0-9-]+\.)*(?:openai|chatgpt)\.com(?::443)?", u.netloc)
    ):
        raise m.Error("Unsupported callback host")
    return u.hostname, (u.path or "/") + ("?" + u.query if u.query else "")


def post(cfg, sub, payload, event_id):
    host, path = callback(sub["url"])
    ts = str(m.now() // 1000)
    body = encode(payload)
    data = (event_id + "." + ts + ".").encode() + body
    keys = [sub["key"]]
    if sub.get("rotate_until", 0) > m.now():
        keys.append(sub["previous"])
    signatures = []
    for key in keys:
        digest = hmac.digest(base64.b64decode(key, validate=True), data, "sha256")
        signatures.append("v1," + base64.b64encode(digest).decode())
    headers = {
        "Content-Type": "application/json",
        "webhook-id": event_id,
        "webhook-timestamp": ts,
        "webhook-signature": " ".join(signatures),
        "X-MCP-Subscription-Id": sub["sid"],
    }
    conn = http.client.HTTPSConnection(host, timeout=8)
    try:
        conn.sock = transport.tls(host, cfg.get("proxy"))
        conn.request("POST", path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read(16385)
    finally:
        conn.close()


def notify(cfg, item):
    sub = transport.private(cfg, "subscription", "load")
    if not sub or sub["sid"] != item["subscription"] or sub["expires"] <= m.now():
        return False, "dot-unavailable", True
    ref = item["ticket"]
    payload = {
        "eventId": ref,
        "name": EVENT,
        "timestamp": iso(item["event_at"]),
        "data": {"room": cfg["room"], "ticket": ref, "kind": "message"},
    }
    code, _ = post(cfg, sub, payload, ref)
    return 200 <= code < 300, "dot-http-" + str(code), code in (408, 425, 429) or code >= 500


def subscription_id(cfg, params):
    delivery = params["delivery"]
    if (
        params.get("name") != EVENT
        or params.get("arguments") != {"room": cfg["room"]}
        or delivery["mode"] != "webhook"
    ):
        raise m.Error("Unexpected event or room")
    url = delivery["url"]
    callback(url)
    return "sub_" + hashlib.sha256(encode([cfg["id"], EVENT, cfg["room"], url])).hexdigest()[:32]


def current(db):
    return db.execute("SELECT * FROM dot_subscription WHERE slot=1").fetchone()


def check_binding(db, sid):
    row = current(db)
    if row and row["sid"] != sid:
        raise m.Error("Another callback is bound. Retire it locally first")
    return row


class VerificationError(Exception):
    pass


def verify(cfg, sub):
    nonce = secrets.token_urlsafe(32)
    try:
        code, raw = post(
            cfg,
            sub,
            {"type": "verification", "challenge": nonce},
            "verify_" + secrets.token_hex(16),
        )
        if (
            200 <= code < 300
            and len(raw) <= 16384
            and hmac.compare_digest(json.loads(raw)["challenge"], nonce)
        ):
            return
    except (m.Error, KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
        pass
    raise VerificationError()


def subscribe(db, cfg, params):
    sid = subscription_id(cfg, params)
    delivery = params["delivery"]
    secret = delivery["secret"]
    ttl = params.get("ttlMs", MAX_TTL)
    if ttl is not None and (type(ttl) is not int or ttl < 1):
        raise m.Error("Invalid TTL")
    if (
        not secret.startswith("whsec_")
        or not 24 <= len(base64.b64decode(secret[6:], validate=True)) <= 64
    ):
        raise m.Error("Invalid secret")
    row = check_binding(db, sid)
    previous = transport.private(cfg, "subscription", "load") if row else None
    sub = {"sid": sid, "url": delivery["url"], "key": secret[6:]}
    cached = (
        row
        and row["expires"] > m.now()
        and 0 <= m.now() - row["verified"] < VERIFY_CACHE
        and previous
        and all(previous.get(k) == v for k, v in sub.items())
    )
    if not cached:
        verify(cfg, sub)
    with m.write(db):
        fresh = check_binding(db, sid)
        if fresh != row:
            raise m.Error("Subscription changed concurrently. Retry")
        now = m.now()
        verified = row["verified"] if cached else now
        # Grant at most 30 days, including when the caller requests no expiry.
        expiry = now + min(ttl or MAX_TTL, MAX_TTL)
        sub["expires"] = expiry
        if previous and previous.get("sid") == sid and row["expires"] > now:
            if previous["key"] != sub["key"]:
                sub.update(previous=previous["key"], rotate_until=now + ROTATION)
            elif previous.get("rotate_until", 0) > now:
                sub.update(previous=previous["previous"], rotate_until=previous["rotate_until"])
        transport.private(cfg, "subscription", "store", sub)
        db.execute(
            "INSERT OR REPLACE INTO dot_subscription VALUES(1,?,?,?)", (sid, expiry, verified)
        )
    return {"id": sid, "refreshBefore": iso(expiry), "cursor": None, "truncated": False}


def retire(db, cfg, sid=None):
    with m.write(db):
        row = current(db)
        if not row or (sid is not None and sid != row["sid"]):
            return {}
        if sid is None:
            if (
                row["expires"] > m.now()
                or db.execute(
                    "SELECT 1 FROM jobs WHERE closed IS NULL AND 'dot' IN (sender,recipient)"
                ).fetchone()
            ):
                raise m.Error("Unsubscribe Dot and drain its jobs before clearing the binding")
            db.execute("DELETE FROM dot_subscription")
        else:
            # Retain an opaque pin. Never redirect pending work to a new subscription.
            db.execute("UPDATE dot_subscription SET expires=0")
        transport.private(cfg, "subscription", "delete")
    return {}


def schema(*names):
    return {
        "type": "object",
        "properties": {key: {"type": "string"} for key in names},
        "required": list(names),
        "additionalProperties": False,
    }


def handle(db, cfg, method, p):
    if not m.setting(db, "dot_name"):
        raise m.Error("Dot is not configured")
    common = {"capabilities": CAPS, "serverInfo": INFO}
    if method == "initialize":
        versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        v = p.get("protocolVersion")
        return dict(common, protocolVersion=v if v in versions else versions[-1])
    if method == "server/discover":
        return dict(common, resultType="complete", supportedVersions=["2026-07-28"])
    if method == "ping":
        return {}
    if method == "events/list":
        return {
            "events": [
                {
                    "name": EVENT,
                    "description": "A letter is available in the local Agent Relay mailbox.",
                    "delivery": ["webhook"],
                    "inputSchema": schema("room"),
                    "payloadSchema": schema("room", "ticket", "kind"),
                }
            ]
        }
    if method == "events/subscribe":
        return subscribe(db, cfg, p)
    if method == "events/unsubscribe":
        return retire(db, cfg, subscription_id(cfg, p))
    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": "ack_relay_event",
                    "description": "Record receipt only. Does not read or claim mail.",
                    "inputSchema": schema("ticket"),
                    "annotations": {
                        "idempotentHint": True,
                        "destructiveHint": False,
                        "readOnlyHint": False,
                        "openWorldHint": False,
                    },
                }
            ]
        }
    if method == "tools/call" and p.get("name") == "ack_relay_event":
        ref = p["arguments"]["ticket"]
        with m.write(db):
            row = db.execute(
                """SELECT job,phase FROM letters WHERE target='dot' AND ticket=?
                           AND attempts>0 AND state IN ('sending','notified','ready')""",
                (ref,),
            ).fetchone()
            if not row or not m.dot_active(db) or m.setting(db, "paused"):
                raise m.Error("Invalid receipt")
            if not db.execute(
                "SELECT 1 FROM events WHERE job=? AND phase=? AND stage='receipt'", tuple(row)
            ).fetchone():
                m.record(db, *row, "receipt", m.now())
        return {"content": [{"type": "text", "text": "Receipt recorded"}]}
    raise LookupError()


def rpc(db, cfg, msg):
    if not isinstance(msg, dict) or "id" not in msg:
        return None
    out = {"jsonrpc": "2.0", "id": msg["id"]}
    try:
        if msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("params", {}), dict):
            raise ValueError()
        out["result"] = handle(db, cfg, msg["method"], msg.get("params", {}))
    except VerificationError:
        out["error"] = {
            "code": -32015,
            "message": "CallbackEndpointError",
            "data": {"reason": "challenge_failed"},
        }
    except (AttributeError, ValueError, TypeError, KeyError, RecursionError):
        out["error"] = {"code": -32602, "message": "Invalid params"}
    except LookupError:
        out["error"] = {"code": -32601, "message": "Method not found"}
    except Exception:
        out["error"] = {"code": -32000, "message": "Request refused or private storage unavailable"}
    return out


def stdio(db, cfg):
    from .dispatch import ping

    for raw in iter(lambda: sys.stdin.buffer.readline(MAX_INPUT + 1), b""):
        if len(raw) > MAX_INPUT:
            return
        try:
            msg = json.loads(raw)
            reply = rpc(db, cfg, msg)
            if (
                reply
                and "result" in reply
                and msg.get("method") in ("events/subscribe", "events/unsubscribe")
            ):
                ping()
        except (ValueError, RecursionError):
            reply = {
                "id": None,
                "jsonrpc": "2.0",
                "error": {"code": -32700, "message": "Parse error"},
            }
        if reply is not None:
            print(json.dumps(reply), flush=True)
