import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agent_relay import mailbox as m
from agent_relay import migration


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(tmp) / "source mailbox.db"
        self.db = self.enterContext(closing(m.connect(":memory:")))
        self.old = self.enterContext(closing(sqlite3.connect(self.path, isolation_level=None)))
        self.old.executescript("""CREATE TABLE codex_bindings(alias,sid,enabled,registered);
        CREATE TABLE mailbox(closed,body);
        INSERT INTO mailbox VALUES(123,'private text');""")
        self.rows = [
            ("codex-a", str(uuid.uuid4()), 1, 1234),
            ("codex-sdeadbeef", str(uuid.uuid4()), 0, 5678),
        ]
        self.old.executemany("INSERT INTO codex_bindings VALUES(?,?,?,?)", self.rows)

    def test_dry_run_and_repeat(self):
        before = self.path.read_bytes()
        preview = migration.import_sessions(self.db, self.path)
        self.assertEqual(preview["added"], 0)
        self.assertNotIn(self.rows[0][1], str(preview))
        self.assertEqual(self.db.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)
        self.assertEqual(migration.import_sessions(self.db, self.path, True)["added"], 2)
        self.assertEqual(migration.import_sessions(self.db, self.path, True)["unchanged"], 2)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn("private text", "".join(self.db.iterdump()))
        for addr, sid, enabled, _ in self.rows:
            with patch.dict(os.environ, CODEX_THREAD_ID=sid):
                if enabled:
                    self.assertEqual(m.actor(self.db, "self", True), (addr, False))
                else:
                    with self.assertRaises(m.Error):
                        m.actor(self.db, "self", True)

    def test_legacy_mailbox_view(self):
        self.old.executescript("""
            DROP TABLE mailbox;
            CREATE TABLE letters(ticket,thread,phase,body,attempts,due);
            CREATE TABLE signals(ticket,closed);
            INSERT INTO letters VALUES(1,'a','request','private text',1,NULL);
            INSERT INTO signals VALUES(1,NULL);
            CREATE VIEW mailbox AS SELECT l.thread,l.phase,l.body,l.attempts,l.due,s.*
                FROM letters l JOIN signals s ON s.ticket=l.ticket;
        """)
        with self.assertRaisesRegex(m.Error, "Drain the source"):
            migration.import_sessions(self.db, self.path, True)
        self.old.execute("UPDATE signals SET closed=123")
        result = migration.import_sessions(self.db, self.path)
        self.assertEqual(len(result["bindings"]), 2)
        self.assertEqual(result["added"], 0)
        self.assertEqual(migration.import_sessions(self.db, self.path, True)["added"], 2)
        self.assertNotIn("private text", "".join(self.db.iterdump()))

    def test_source_in_flight(self):
        self.old.execute("INSERT INTO mailbox VALUES(NULL,'open')")
        with self.assertRaises(m.Error):
            migration.import_sessions(self.db, self.path, True)

    def test_destination_in_flight(self):
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid.uuid4())):
            m.set_flag(self.db, "paired", True)
            m.ask(self.db, "self", "bot", "busy")
        with self.assertRaises(m.Error):
            migration.import_sessions(self.db, self.path, True)

    def test_rollback_on_conflict(self):
        self.db.execute("INSERT INTO sessions VALUES('codex-b',?,1234,1)", (self.rows[1][1],))
        with self.assertRaises(m.Error):
            migration.import_sessions(self.db, self.path, True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM sessions").fetchone()[0], 1)

    def test_malformed_source(self):
        self.old.execute("UPDATE codex_bindings SET alias='bot'")
        with self.assertRaises(m.Error):
            migration.import_sessions(self.db, self.path, True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)

    def test_prior_agent_relay_schema(self):
        source = self.path.parent / "previous.sqlite"
        with closing(m.connect(source)) as db:
            with patch.dict(os.environ, CODEX_THREAD_ID=self.rows[0][1]):
                m.actor(db, "self", True)
            m.set_flag(db, "paired", True)
        result = migration.import_sessions(self.db, source, True)
        self.assertEqual(result["added"], 1)
        self.assertFalse(m.setting(self.db, "paired"))
