"""Read a dedicated synthetic mailbox without printing bodies, thread IDs or credentials."""

import argparse
import json
import math
import re
import sqlite3
import statistics
from collections import Counter
from contextlib import closing
from pathlib import Path


def summarize(rows):
    times = sorted(r["ms"]["closed"] for r in rows if r["verified"])
    if not times:
        return {"verified": 0}
    return dict(
        verified=len(times),
        mean_ms=round(statistics.mean(times), 1),
        median_ms=statistics.median(times),
        p90_ms=times[math.ceil(0.9 * len(times)) - 1],
        min_ms=min(times),
        max_ms=max(times),
    )


PAIRS = {"session-bot": "CG", "dot-bot": "DG", "session-dot": "CD"}


def endpoint(address):
    if address in ("bot", "dot"):
        return "G" if address == "bot" else "D"
    return "C" if address.startswith("codex-") else "?"


def receipt_matches(target, detail):
    kind = endpoint(target)
    if kind == "D":
        return bool(re.fullmatch(r"dot-http-2[0-9]{2}", detail))
    if kind == "G":
        return detail == "http-200"
    return kind == "C" and detail in {"queue", "queue-resume-warning"}


def audit(db, batch, count, sessions, pair="session-bot", allow_sync=False):
    groups = PAIRS[pair]
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    jobs = db.execute("SELECT * FROM jobs ORDER BY started").fetchall()
    unique = Counter()
    rows = []
    aliases = {}
    for j in jobs:
        group = endpoint(j["sender"])
        ends = (j["sender"], j["recipient"])
        who = next((a for a in ends if endpoint(a) == "C"), None)
        address = aliases.setdefault(who, len(aliases) + 1) if who else None
        messages = db.execute(
            "SELECT * FROM letters WHERE job=? ORDER BY phase", (j["id"],)
        ).fetchall()
        q = messages[0]
        a = messages[1] if len(messages) > 1 else None
        # Only the controlled arithmetic test format is graded.
        pattern = rf"({re.escape(batch)}-{group}[0-9]{{2}})\s*[:：]\s*(\d{{1,4}})\s*[×*x]\s*(\d{{1,4}})\s*[-−]\s*(\d{{1,4}})"
        m = re.search(pattern, q["body"])
        tag = m[1] if m else "unexpected"
        unique[tag] += 1
        correct = False
        if m and a:
            x, y, z = map(int, m.groups()[1:])
            correct = a["body"].strip() == f"{tag}={x * y - z}"
        events = db.execute("SELECT * FROM events WHERE job=? ORDER BY id", (j["id"],)).fetchall()
        c = Counter((e["phase"], e["stage"]) for e in events)
        closed = j["closed"]
        steps = Counter((e["phase"], e["stage"], e["detail"]) for e in events)
        claim = (
            steps["request", "read", j["recipient"]]
            == steps["result", "read", j["sender"]]
            == steps["result", "close", j["sender"]]
            == 1
        )
        once = all(
            c[(phase, stage)] == 1
            for phase, stage in [
                ("request", "queued"),
                ("request", "read"),
                ("result", "queued"),
                ("result", "read"),
                ("result", "close"),
            ]
        )
        transport = True
        sync = bool(
            a
            and not a["attempts"]
            and a["offered"]
            and c["result", "offered"] == 1
            and a["claimed"] == a["offered"]
            and closed
            and 0 <= closed - a["offered"] < 30000
        )
        for letter in messages:
            if letter["phase"] == "result" and sync and allow_sync:
                continue
            if not any(
                e["phase"] == letter["phase"]
                and e["stage"] == "accepted"
                and receipt_matches(letter["target"], e["detail"])
                for e in events
            ):
                transport = False
        route = bool(
            a
            and a["target"] == j["sender"]
            and q["target"] == j["recipient"]
            and {endpoint(a) for a in ends} == set(groups)
            and (not who or db.execute("SELECT 1 FROM sessions WHERE address=?", (who,)).fetchone())
        )
        t = j["started"]

        def delta(value):
            return value - t if value else None

        times = dict(
            request_accepted=delta(q["accepted"]),
            read=delta(q["claimed"]),
            replied=delta(a and a["queued"]),
            result_accepted=delta(a and a["accepted"]),
            return_read=delta(a and a["claimed"]),
            closed=delta(closed),
        )
        rows.append(
            dict(
                case=tag,
                session=address,
                direction=group,
                sync=sync,
                verified=bool(closed and correct and claim and once and route and transport),
                answer_ok=correct,
                unique_actions=once,
                route_ok=route,
                receipts=transport,
                attempts=[letter["attempts"] for letter in messages],
                renewals=sum(letter["generation"] for letter in messages),
                resume_warnings=sum(e["detail"] == "queue-resume-warning" for e in events),
                ms=times,
            )
        )
    expected = Counter(f"{batch}-{group}{i:02d}" for group in groups for i in range(1, count + 1))
    good = db.execute("PRAGMA quick_check").fetchall()
    checks = {
        "exact_cases": unique == expected,
        "sessions": len(aliases),
        "all_closed": bool(rows) and all(r["ms"]["closed"] is not None for r in rows),
        "all_verified": bool(rows) and all(r["verified"] for r in rows),
        "both_directions_per_session": len(aliases) == sessions
        and all(
            {r["direction"] for r in rows if r["session"] == alias} == set(groups)
            for alias in aliases.values()
        ),
        "db_ok": len(good) == 1
        and good[0][0] == "ok"
        and not db.execute("PRAGMA foreign_key_check").fetchone(),
    }
    return dict(
        passed=all(value for key, value in checks.items() if key != "sessions")
        and len(aliases) == sessions,
        checks=checks,
        pair=pair,
        **{
            name: summarize([r for r in rows if r["direction"] == letter])
            for letter, name in [("C", "codex"), ("D", "dot"), ("G", "grok")]
            if letter in groups
        },
        cases=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path)
    parser.add_argument("batch")
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--sessions", type=int)
    parser.add_argument("--pair", choices=PAIRS, default="session-bot")
    parser.add_argument(
        "--allow-sync",
        action="store_true",
        help="Allow a verified synchronous reply instead of requiring a second wake",
    )
    args = parser.parse_args()
    if args.sessions is None:
        args.sessions = 0 if args.pair == "dot-bot" else 3
    path = (args.prefix / "state/mailbox.sqlite3").resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        result = audit(db, args.batch, args.count, args.sessions, args.pair, args.allow_sync)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
