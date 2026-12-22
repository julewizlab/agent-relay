"""Offline process exercise. Uses disposable agents and no external accounts or network."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(ok):
    if not ok:
        raise RuntimeError("Local protocol assertion failed")


def run(count):
    # Build a separate temporary instance with no webhook, no live worker and no external adapter.
    with tempfile.TemporaryDirectory(prefix="relay demo ") as temp:
        root = Path(temp).resolve()
        (root / "state").mkdir(mode=0o700)
        lib = root / "lib/agent_relay"
        shutil.copytree(ROOT / "src/agent_relay", lib, ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(root / "lib"))
        from agent_relay import dispatch as dispatch
        from agent_relay import mailbox as m

        (root / "settings.json").write_text(
            json.dumps(dict(prefix=str(root), room="offline", hourly_limit=6 * count))
        )
        sids = [str(uuid.uuid4()) for _ in range(3)]

        def invoke(who, verb, *args, text=None):
            env = {"HOME": str(root), "PATH": "/usr/bin:/bin"}
            if who not in ("bot", "dot"):
                env["CODEX_THREAD_ID"] = who
            p = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-S",
                    str(lib / "entry.py"),
                    verb,
                    who if who in ("bot", "dot") else "self",
                    *args,
                ],
                input=text,
                env=env,
                text=True,
                capture_output=True,
                timeout=8,
                check=True,
            )
            return json.loads(p.stdout)

        before = Path.cwd()
        os.chdir(root / "state")
        try:
            with (
                closing(m.connect("mailbox.sqlite3")) as db,
                dispatch.listen(dispatch.SOCK) as socket_,
            ):
                socket_.settimeout(5)
                m.set_flag(db, "paired", True)

                db.execute("INSERT INTO settings VALUES('dot_name','Simulated Dot')")
                db.execute(
                    "INSERT INTO dot_subscription VALUES(1,'offline',?,?)",
                    (m.now() + 600000, m.now()),
                )
                m.set_default(db, "bot", "dot")

                def simulated_delivery(who):
                    socket_.recv(1)
                    item = dispatch.reserve(db)
                    check(item and (item["sid"] or item["target"]) == who)
                    dispatch.finish(db, item, True, "offline-simulator")
                    return item["ticket"], invoke(who, "read", item["ticket"])

                addresses = {}
                for i in range(count):
                    session = sids[i % 3]
                    routes = [
                        (session, "bot"),
                        ("bot", session),
                        (session, "dot"),
                        ("dot", session),
                        ("bot", "dot"),
                        ("dot", "bot"),
                    ]
                    for route, (sender, target) in enumerate(routes):
                        x, y, z = 9 + i, 7 + route, 3
                        tag = f"OFF-{route}-{i + 1:02d}"
                        q = f"{tag}: {x}*{y}-{z}"
                        a = f"{tag}={x * y - z}"
                        extra = []
                        if target == session:
                            extra = ["--to", addresses[session]]
                        elif sender == session and target == "dot":
                            extra = ["--to", "dot"]
                        j = invoke(sender, "ask", "--async", *extra, text=q)
                        if sender == session:
                            check(addresses.setdefault(session, j["from"]) == j["from"])
                        ref, letter = simulated_delivery(target)
                        check(letter["text"] == q and letter["job"] == j["job"])
                        invoke(target, "reply", ref, text=a)
                        ref, result = simulated_delivery(sender)
                        check(
                            result["job"] == j["job"]
                            and result["text"] == a
                            and result["original"] == q
                        )
                        check(invoke(sender, "close", ref)["closed"])
                rows = db.execute("SELECT state,attempts FROM letters").fetchall()
                check(len(rows) == 12 * count and all(tuple(r) == ("done", 1) for r in rows))
                check(
                    db.execute("SELECT count(*) FROM jobs WHERE closed IS NOT NULL").fetchone()[0]
                    == 6 * count
                )
                check(db.execute("PRAGMA quick_check").fetchone()[0] == "ok")
                check(dispatch.reserve(db) is None)
                print(
                    json.dumps(
                        dict(
                            mode="offline-simulation",
                            live=False,
                            simulated_sessions=len(addresses),
                            routes=6,
                            questions_per_route=count,
                            questions_closed=6 * count,
                            total_letters=len(rows),
                            pending=0,
                        )
                    )
                )
        finally:
            os.chdir(before)
            sys.path.pop(0)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=1)
    run(parser.parse_args().rounds)
