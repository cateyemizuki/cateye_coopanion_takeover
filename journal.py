"""The remote event log is the authority for the desktop history."""

from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from time import time
from uuid import uuid4


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def now():
    return datetime.now(timezone.utc).isoformat()


class Journal:
    def __init__(self, path):
        self.path = path
        with closing(self.open()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bridge_identity (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS bridge_message (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT UNIQUE NOT NULL, session_id TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_media (
                    seq INTEGER NOT NULL, part INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(seq, part)
                );
                CREATE TABLE IF NOT EXISTS bridge_submission (
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL, state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_media_expiry (
                    seq INTEGER PRIMARY KEY, expires INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS bridge_session_seq ON bridge_message(session_id,seq);
            """)
            db.execute("INSERT INTO bridge_identity SELECT ? WHERE NOT EXISTS (SELECT 1 FROM bridge_identity)",
                       (uuid4().hex,))
            self.epoch = db.execute("SELECT id FROM bridge_identity").fetchone()[0]

    def open(self):
        return sqlite3.connect(self.path, timeout=0.75)

    def capture(self, key, session, record, *, media_days=0):
        binaries = []
        expires = int(time()) + media_days * 86400

        def strip(value):
            if isinstance(value, list):
                return [strip(item) for item in value]
            if not isinstance(value, dict):
                return value
            result = {k: strip(v) for k, v in value.items() if k != "binary_data_base64"}
            data = value.get("binary_data_base64")
            if media_days and isinstance(data, str) and data:
                result["media"] = {"part": len(binaries), "size": len(data), "type": value.get("type")}
                result["media"]["expires"] = expires
                binaries.append(data)
            return result

        with closing(self.open()) as db, db:
            insert = db.execute("INSERT OR IGNORE INTO bridge_message (key,session_id,data) VALUES (?,?,?)",
                                (key, session, encode(strip(record))))
            if not insert.rowcount:
                return db.execute("SELECT seq FROM bridge_message WHERE key=?", (key,)).fetchone()[0]
            seq = insert.lastrowid
            if binaries:
                db.execute("INSERT INTO bridge_media_expiry VALUES (?,?)", (seq, expires))
            db.executemany("INSERT INTO bridge_media (seq,part,data) VALUES (?,?,?)",
                           ((seq, i, value) for i, value in enumerate(binaries)))
            return seq

    def expire_media(self):
        # Only new media has an expiry. Leave pre-upgrade data alone.
        with closing(self.open()) as db, db:
            cutoff = int(time())
            db.execute("DELETE FROM bridge_media WHERE seq IN "
                       "(SELECT seq FROM bridge_media_expiry WHERE expires<=?)", (cutoff,))
            db.execute("DELETE FROM bridge_media_expiry WHERE expires<=?", (cutoff,))

    def page(self, after, sessions, media_sessions):
        events = []
        size = 0
        if not sessions:
            return events, False
        placeholders = ",".join("?" for _ in sessions)
        with closing(self.open()) as db:
            rows = db.execute("SELECT seq,session_id,data FROM bridge_message WHERE seq>? "
                              f"AND session_id IN ({placeholders}) ORDER BY seq LIMIT 25", (after, *sessions))
            for seq, session, data in rows:
                size += len(data.encode("utf-8"))
                if len(events) == 24 or (events and size > 192 * 1024):
                    return events, True
                record = json.loads(data)
                if session not in media_sessions:
                    record.pop("segments", None)
                events.append({"seq": seq, "session": session, **record})
        return events, False

    def media(self, seq, part, offset, media_sessions):
        with closing(self.open()) as db:
            row = db.execute("SELECT length(m.data), substr(m.data,?+1,131072), b.session_id "
                             "FROM bridge_media m JOIN bridge_message b USING(seq) "
                             "LEFT JOIN bridge_media_expiry e USING(seq) "
                             "WHERE m.seq=? AND m.part=? AND (e.expires IS NULL OR e.expires>?)",
                             (offset, seq, part, int(time()))).fetchone()
        if row is None or row[2] not in media_sessions:
            return None
        return {"size": row[0], "offset": offset, "data": row[1]}

    def get(self, key):
        with closing(self.open()) as db:
            row = db.execute("SELECT session_id,data FROM bridge_message WHERE key=?", (key,)).fetchone()
        return (row[0], json.loads(row[1])) if row else None

    def claim(self, ident, digest):
        with closing(self.open()) as db, db:
            added = db.execute("INSERT OR IGNORE INTO bridge_submission VALUES (?,?,'processing')", (ident, digest))
            if added.rowcount:
                return "new"
            existing_digest, state = db.execute("SELECT digest,state FROM bridge_submission WHERE id=?", (ident,)).fetchone()
            return state if existing_digest == digest else "conflict"

    def finish(self, ident, state):
        with closing(self.open()) as db, db:
            db.execute("UPDATE bridge_submission SET state=? WHERE id=?", (state, ident))
