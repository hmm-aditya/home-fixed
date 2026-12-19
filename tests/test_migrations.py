import shutil
import sqlite3
from pathlib import Path

import pytest

from app.migrations import LATEST_VERSION, current_version, migrate

SNAPSHOT = Path(__file__).resolve().parent.parent / "data" / "prod_snapshot.db"


@pytest.fixture()
def snapshot(tmp_path):
    path = tmp_path / "prod.db"
    shutil.copy2(SNAPSHOT, path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    yield conn, path
    conn.close()


def _lead(conn, lead_id):
    return conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()


def test_migration_keeps_every_lead(snapshot):
    conn, path = snapshot
    before = conn.execute("SELECT id, message, phone FROM leads ORDER BY id").fetchall()
    report = migrate(conn, str(path))
    after = conn.execute("SELECT id, message, phone FROM leads ORDER BY id").fetchall()

    assert [tuple(r) for r in before] == [tuple(r) for r in after]
    assert current_version(conn) == LATEST_VERSION
    assert report["backup"] and Path(report["backup"]).exists()


def test_backup_is_a_full_copy(snapshot):
    conn, path = snapshot
    report = migrate(conn, str(path))
    backup = sqlite3.connect(report["backup"])
    assert backup.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 150
    assert backup.execute("PRAGMA user_version").fetchone()[0] == 0
    backup.close()


def test_retry_duplicates_are_marked_not_deleted(snapshot):
    conn, path = snapshot
    migrate(conn, str(path))
    # Same submission_id, delivered 3 times.
    assert _lead(conn, 110)["duplicate_of"] is None
    assert _lead(conn, 111)["duplicate_of"] == 110
    assert _lead(conn, 112)["duplicate_of"] == 110
    # Legacy rows without submission_id: same phone + message seconds apart.
    assert _lead(conn, 12)["duplicate_of"] == 11
    assert _lead(conn, 13)["duplicate_of"] == 11
    # Same person writing again a different day is not a duplicate.
    assert _lead(conn, 125)["duplicate_of"] is None
    # Each original has exactly one dedupe key; new retries now hit the unique index.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO leads (submission_id, dedupe_key, name, phone, email, message, urgency) "
            "VALUES ('sub_899ca782e3236d1a', 'sub:sub_899ca782e3236d1a', 'x', 'x', '', 'x', 'routine')"
        )


def test_missed_emergencies_raised_and_flagged(snapshot):
    conn, path = snapshot
    migrate(conn, str(path))
    # Tuesday Nov 10, 7:33pm: water through the light fixture, tagged routine.
    lead = _lead(conn, 62)
    assert lead["urgency"] == "emergency"
    assert lead["needs_review"] == 1
    change = conn.execute(
        "SELECT old_value, new_value FROM lead_changes WHERE lead_id = 62 AND field = 'urgency'"
    ).fetchone()
    assert tuple(change) == ("routine", "emergency")
    # A routine lead stays routine.
    assert _lead(conn, 4)["urgency"] == "routine"


def test_after_hours_recomputed_in_austin_time(snapshot):
    conn, path = snapshot
    migrate(conn, str(path))
    # 13:27 UTC Monday = 7:27am Austin: closed. Was stored as open.
    assert _lead(conn, 1)["after_hours"] == 1
    # 20:50 UTC Monday = 2:50pm Austin: open. Was stored as closed.
    assert _lead(conn, 6)["after_hours"] == 0


def test_every_change_is_audited(snapshot):
    conn, path = snapshot
    migrate(conn, str(path))
    changes = conn.execute("SELECT COUNT(*) FROM lead_changes").fetchone()[0]
    flagged = conn.execute(
        "SELECT COUNT(*) FROM leads WHERE duplicate_of IS NOT NULL OR needs_review = 1"
    ).fetchone()[0]
    assert changes >= flagged > 0


def test_migration_is_idempotent(snapshot):
    conn, path = snapshot
    migrate(conn, str(path))
    changes = conn.execute("SELECT COUNT(*) FROM lead_changes").fetchone()[0]
    report = migrate(conn, str(path))
    assert report["from_version"] == report["to_version"] == LATEST_VERSION
    assert conn.execute("SELECT COUNT(*) FROM lead_changes").fetchone()[0] == changes


def test_failed_migration_rolls_back(snapshot, monkeypatch):
    import app.migrations

    conn, path = snapshot

    def broken(conn, report):
        raise RuntimeError("boom")

    monkeypatch.setattr(app.migrations, "_v1_fix_urgency", broken)
    with pytest.raises(RuntimeError):
        migrate(conn, str(path))
    assert current_version(conn) == 0
    columns = {row[1] for row in conn.execute("PRAGMA table_info(leads)")}
    assert "duplicate_of" not in columns


def test_fresh_database_gets_latest_schema(tmp_path, monkeypatch):
    from app import config, db

    monkeypatch.setattr(db, "settings", config.Settings(db_path=str(tmp_path / "new.db")))
    db.init_db()
    conn = sqlite3.connect(tmp_path / "new.db")
    assert current_version(conn) == LATEST_VERSION
    conn.close()
