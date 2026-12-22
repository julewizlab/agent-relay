"""Real 90 s unclaimed deadline. Both endpoints and provider acceptance are simulated."""

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "src"


def run():
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    with tempfile.TemporaryDirectory(prefix="relay recovery ") as temp:
        root = pathlib.Path(temp).resolve()
        (root / "state").mkdir()
        shutil.copytree(SOURCE, root / "lib", ignore=shutil.ignore_patterns("__pycache__"))
        (root / "settings.json").write_text(
            json.dumps(dict(hourly_limit=20, prefix=str(root), room="simulated"))
        )
        sys.path.insert(0, str(root / "lib"))
        from agent_relay import dispatch as d
        from agent_relay import mailbox as m

        db = m.connect(root / "state/mailbox.sqlite3")
        m.set_flag(db, "paired", True)
        db.execute("INSERT INTO settings VALUES('dot_name','Test Dot')")
        db.execute(
            "INSERT INTO dot_subscription VALUES(1,'fixture',?,?)", (m.now() + 600000, m.now())
        )

        def cli(*args, body="", fail=False):
            cp = subprocess.run(
                [sys.executable, "-IBS", root / "lib/agent_relay/entry.py", *args],
                check=False,
                text=True,
                input=body,
                capture_output=True,
                timeout=10,
                env={"HOME": temp, "PATH": "/usr/bin:/bin"},
            )
            if fail:
                assert cp.returncode == 1 and (
                    "ticket" in cp.stderr or "claimed" in cp.stderr or "expired" in cp.stderr
                )
                return
            assert cp.returncode == 0, cp.stderr[:60]
            return json.loads(cp.stdout)

        def next_letter():
            it = d.reserve(db)
            assert it
            d.finish(db, it, True, "simulated")
            return it

        records = {}
        lost = {}
        seen = set()

        def handle(it):
            target, ref = it["target"], it["ticket"]
            old = lost.get((it["job"], it["phase"]))
            if old:
                assert ref != old["ticket"]
                cli("read", target, old["ticket"], fail=True)
            mail = cli("read", target, ref)
            assert mail["job"] == it["job"]
            assert (it["job"], it["phase"]) not in seen
            seen.add((it["job"], it["phase"]))
            cli("read", target, ref, fail=True)
            if it["phase"] == "request":
                cli("reply", target, ref, body="42")
                cli("reply", target, ref, body="repeat", fail=True)
            else:
                assert mail["text"] == "42"
                cli("close", target, ref)
                cli("close", target, ref, fail=True)

        for sender, recipient in [("dot", "bot"), ("bot", "dot")]:
            for which in ["request", "result"]:
                j = cli("ask", sender, "--to", recipient, "--async", body="6*7? " + which)
                records[j["job"]] = dict(sender=sender, dropped=which)
                it = next_letter()
                if which == "result":
                    handle(it)
                    it = next_letter()
                assert it["phase"] == which and j["job"] == it["job"]
                lost[(it["job"], which)] = it
        assert not d.reserve(db)
        print(
            "Four simulated deliveries withheld. Real deadlines active.",
            file=sys.stderr,
            flush=True,
        )
        db.close()
        db = m.connect(root / "state/mailbox.sqlite3")
        deadline = time.monotonic() + 120
        while (due := d.next_due(db)) is not None:
            assert time.monotonic() < deadline
            time.sleep(max(0, (due - m.now()) / 1000 + 0.008))
            handle(next_letter())
        for j, rec in records.items():
            stages = dict(
                db.execute("select stage,count(*) from events where job=? group by stage", (j,))
            )
            assert (
                stages["renew"] == stages["close"] == 1 and stages["read"] == stages["queued"] == 2
            )
            rec.update(
                ms=db.execute("select closed-started from jobs where id=?", (j,)).fetchone()[0],
                counts=stages,
            )
            assert rec["ms"] >= 90000
        db.close()
        print(json.dumps({"live": False, "closed": 4, "cases": list(records.values())}, indent=2))


if __name__ == "__main__":
    run()
