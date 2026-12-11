import sqlite3

import pytest

from review_docket import db


def test_a_new_cache_gets_the_current_schema(tmp_path):
    conn = db.connect(tmp_path / "var" / "cache.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    columns = {row[1] for row in conn.execute("PRAGMA table_info(pull_requests)")}
    assert {"viewer_pending_at", "tracked_because", "stack_position"} <= columns


def test_reading_is_possible_while_a_sync_holds_the_write_lock(tmp_path):
    path = tmp_path / "cache.db"
    writer = db.connect(path)
    db.set_meta(writer, "last_sync", "2026-12-01T00:00:00Z")
    writer.commit()
    writer.execute("BEGIN IMMEDIATE")
    db.set_meta(writer, "last_sync", "2026-12-02T00:00:00Z")

    reader = sqlite3.connect(path, timeout=0)  # prove the schema check itself needs no lock
    reader.close()
    reader = db.connect(path)
    assert db.get_meta(reader, "last_sync") == "2026-12-01T00:00:00Z"  # the last committed value

    writer.commit()
    assert db.get_meta(reader, "last_sync") == "2026-12-02T00:00:00Z"


def test_an_older_cache_is_upgraded_and_marked_for_a_full_refetch(tmp_path):
    path = tmp_path / "cache.db"
    conn = db.connect(path)
    conn.execute(
        "INSERT INTO pull_requests (id, repo, number, detail_updated_at) VALUES ('PR1', 'o/r', 1, '2026-12-01T00:00:00Z')"
    )
    conn.execute("INSERT INTO pr_events (id, pr_id, kind, created_at, state) VALUES ('E1', 'PR1', 'review', '2026-12-01', 'PENDING')")
    conn.execute("ALTER TABLE pull_requests DROP COLUMN viewer_pending_at")
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()

    upgraded = db.connect(path)
    row = upgraded.execute("SELECT viewer_pending_at, detail_updated_at FROM pull_requests").fetchone()
    assert (row["viewer_pending_at"], row["detail_updated_at"]) == (None, None)
    assert upgraded.execute("SELECT COUNT(*) FROM pr_events").fetchone()[0] == 0


def test_a_cache_from_a_newer_version_is_refused(tmp_path):
    path = tmp_path / "cache.db"
    conn = db.connect(path)
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="newer than this code"):
        db.connect(path)
