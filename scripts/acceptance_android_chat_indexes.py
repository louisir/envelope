"""Offline SQLite replay. Pipe one JSON array in insertion order on stdin.

Each item needs direction and integer created_at_unix_ms. Supply messages
columns where known, and is_group=true for group conversations. Missing fields
model read, delivered chat text with a single peer. No database path, raw rows
or text in the report. Does not measure Android SQLCipher, rendering or I/O.
"""

import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
import sys
import time
from contextlib import closing


LIB = Path(__file__).resolve().parents[1] / "apps/envelope_app/lib"
DIRECT = "peer_key_id = ? AND conversation_id NOT IN (SELECT group_id FROM groups)"
QUEUE = "direction = ? AND delivery_status = ?"


def _load(db, rows):
    source = (LIB / "android_db_store.dart").read_text(encoding="utf-8")
    for name in ("messages", "IF NOT EXISTS groups"):
        sql = re.search(rf"CREATE TABLE {name} \(.+?\n +\)", source, re.S)
        if not sql:
            raise ValueError("unexpected production table definition")
        db.execute(sql[0])
    db.execute("PRAGMA user_version=15")
    keys = [row[1] for row in db.execute("PRAGMA table_info(messages)")]
    insert = f"INSERT INTO messages VALUES ({','.join('?' for _ in keys)})"
    for i, item in enumerate(rows):
        direction = item.get("direction")
        if direction not in ("incoming", "outgoing") or type(item.get("created_at_unix_ms")) is not int:
            raise ValueError(f"invalid direction or integer timestamp at item {i}")
        peer = item.get("peer_key_id", "peer")
        defaults = dict(
            envelope_id=f"msg-{i}", conversation_id=f"direct-{peer}", peer_key_id=peer,
            peer_display_name="Peer", message_counter=i + 1, text="", opaque_envelope_b64="",
            delivery_status="received" if direction == "incoming" else "sent", is_read=1,
        )
        row = defaults | item
        if item.get("is_group", False):
            db.execute("INSERT OR IGNORE INTO groups VALUES (?, 'group', 'owner', 'normal', 1, 1, 1, NULL, 1)",
                       (row["conversation_id"],))
        db.execute(insert, [row.get(k) for k in keys])
    db.commit()
    indexes = re.findall(r"CREATE INDEX IF NOT EXISTS idx_messages_.*?(?=\n +''')", source, re.S)
    if len(indexes) != 3:
        raise ValueError("unexpected production indexes")
    return [sql.replace("${AndroidDeliveryStatus.pending}", "pending") for sql in indexes]


def _queries(peer, indexed):
    tie = ", rowid ASC" if indexed else ""
    direct = " FROM messages WHERE " + DIRECT
    queue = " FROM messages WHERE " + QUEUE
    unread = " FROM messages WHERE direction = ? AND is_read = 0"
    return {
        "page": ("SELECT *" + direct + " ORDER BY created_at_unix_ms DESC" + tie + " LIMIT 50", (peer,)),
        "total": ("SELECT COUNT(*) AS total" + direct, (peer,)),
        "pending": ("SELECT COUNT(*) AS count" + queue, ("outgoing", "pending")),
        "unread_peer": ("SELECT peer_key_id, COUNT(*) AS count" + unread +
                        " AND conversation_id NOT IN (SELECT group_id FROM groups) GROUP BY peer_key_id",
                        ("incoming",)),
        "unread_conversation": ("SELECT conversation_id, COUNT(*) AS count" + unread +
                                " GROUP BY conversation_id", ("incoming",)),
        "next": ("SELECT *" + direct + " ORDER BY created_at_unix_ms DESC" + tie +
                 " LIMIT 50 OFFSET 50", (peer,)),
        "outbox": ("SELECT *" + queue + " ORDER BY created_at_unix_ms ASC" + tie, ("outgoing", "pending")),
        "mailbox": ("SELECT *" + queue + " ORDER BY created_at_unix_ms ASC LIMIT 100",
                    ("outgoing", "server_mailbox")),
        "latest": ("SELECT * FROM messages WHERE direction = ? ORDER BY created_at_unix_ms DESC LIMIT 1",
                   ("outgoing",)),
        "all_rows": ("SELECT rowid, * FROM messages ORDER BY rowid", ()),
    }


def _stats(values):
    return dict(median_ms=round(statistics.median(values) / 1e6, 6),
                p95_ms=round(sorted(values)[math.ceil(len(values) * .95) - 1] / 1e6, 6),
                max_ms=round(max(values) / 1e6, 6))


def _measure(db, queries, repeats):
    hot = ("page", "total", "pending", "unread_peer", "unread_conversation")
    plans = {}
    for name in hot:
        sql, args = queries[name]
        plans[name] = [r[-1] for r in db.execute("EXPLAIN QUERY PLAN " + sql, args)]
    samples = {name: [] for name in (*hot, "combined")}
    for _ in range(repeats):
        total = 0
        for name in hot:
            start = time.perf_counter_ns()
            db.execute(*queries[name]).fetchall()
            elapsed = time.perf_counter_ns() - start
            samples[name].append(elapsed)
            total += elapsed
        samples["combined"].append(total)
    return {"plans": plans, "timing": {name: _stats(values) for name, values in samples.items()}}


def replay(rows, *, peer_key_id=None, repeats=31):
    """Compare a populated v15 schema with the same connection after index installation."""
    if not rows or repeats < 1:
        raise ValueError("need messages and at least one timing sample")
    peer = peer_key_id if peer_key_id is not None else rows[-1].get("peer_key_id", "peer")
    with closing(sqlite3.connect(":memory:")) as db:
        indexes = _load(db, rows)
        old = _queries(peer, False)
        expected = {name: db.execute(*q).fetchall() for name, q in old.items()}
        if not expected["page"]:
            raise ValueError("provide peer_key_id with direct messages")
        before = _measure(db, old, repeats)
        start = time.perf_counter_ns()
        for sql in indexes:
            db.execute(sql)
        setup = time.perf_counter_ns() - start
        new = _queries(peer, True)
        for name, query in new.items():
            if db.execute(*query).fetchall() != expected[name]:
                raise AssertionError(f"indexed result differs for {name}")
        after = _measure(db, new, repeats)
    return dict(sqlite=sqlite3.sqlite_version, rows=len(rows), direct=expected["total"][0][0],
                repeats=repeats, matched=list(expected), setup_ms=round(setup / 1e6, 6),
                before=before, after=after)


if __name__ == "__main__":
    print(json.dumps(replay(json.load(sys.stdin.buffer)), indent=2))
