"""Versioned schema + data migrations, tracked with SQLite's PRAGMA user_version.

Rules:
- Every migration runs in one transaction: it fully applies or not at all.
- A database that already holds leads is backed up before anything changes.
- Nothing is deleted. Duplicate rows are marked, not removed. Every value a
  migration changes is written to `lead_changes` with the old value, so any
  change can be reviewed or reversed.
"""

import logging
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

from app.hours import from_db_timestamp, is_business_hours
from app.llm import URGENCY_LEVELS
from app.triage_rules import emergency_signal

logger = logging.getLogger(__name__)

# Legacy rows (before the form builder sent submission_id) count as the same
# delivery when phone and message match within this window. Retries in the
# data land 2-8 seconds apart.
LEGACY_DUPLICATE_WINDOW = timedelta(seconds=120)


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _log_change(conn, lead_id: int, field: str, old, new, reason: str, migration: str) -> None:
    conn.execute(
        """INSERT INTO lead_changes (lead_id, field, old_value, new_value, reason, changed_by)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (lead_id, field, None if old is None else str(old), None if new is None else str(new), reason, migration),
    )


# ---------------------------------------------------------------------------
# v1: idempotent webhook processing + repair of existing data
# ---------------------------------------------------------------------------


def _v1_schema(conn: sqlite3.Connection) -> None:
    existing = _columns(conn, "leads")
    new_columns = {
        # Idempotency key for a form submission: one lead, one text, however many retries.
        "dedupe_key": "TEXT",
        # Set on rows that are extra copies of another lead (from retries). Kept, not deleted.
        "duplicate_of": "INTEGER REFERENCES leads(id)",
        # received -> processed | failed. Legacy rows are 'processed'.
        "status": "TEXT NOT NULL DEFAULT 'processed'",
        # 1 when a person should double-check this lead (AI triage failed, or a
        # migration changed its urgency).
        "needs_review": "INTEGER NOT NULL DEFAULT 0",
        # Which part decided urgency: llm | rules | fallback | legacy
        "triage_source": "TEXT",
        # sent | failed | skipped (no phone). NULL for legacy rows: unknown.
        "reply_status": "TEXT",
        "reply_sent_at": "TEXT",
        "processed_at": "TEXT",
        "error": "TEXT",
    }
    for name, ddl in new_columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {name} {ddl}")

    conn.execute(
        """CREATE TABLE IF NOT EXISTS lead_changes (
               id         INTEGER PRIMARY KEY AUTOINCREMENT,
               lead_id    INTEGER NOT NULL REFERENCES leads(id),
               field      TEXT NOT NULL,
               old_value  TEXT,
               new_value  TEXT,
               reason     TEXT NOT NULL,
               changed_by TEXT NOT NULL,
               changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
           )"""
    )


def _v1_mark_duplicates(conn: sqlite3.Connection, report: Dict) -> None:
    rows = conn.execute(
        "SELECT id, submission_id, phone, message, created_at FROM leads "
        "WHERE duplicate_of IS NULL ORDER BY id"
    ).fetchall()
    first_by_submission: Dict[str, int] = {}
    last_legacy: Dict[Tuple[str, str], Tuple[int, datetime]] = {}
    duplicates: List[Tuple[int, int]] = []

    for row in rows:
        created = from_db_timestamp(row["created_at"])
        if row["submission_id"]:
            original = first_by_submission.get(row["submission_id"])
            if original is None:
                first_by_submission[row["submission_id"]] = row["id"]
            else:
                duplicates.append((row["id"], original))
            continue

        key = (row["phone"].strip(), row["message"].strip())
        previous = last_legacy.get(key)
        if previous and created - previous[1] <= LEGACY_DUPLICATE_WINDOW:
            duplicates.append((row["id"], previous[0]))
        else:
            last_legacy[key] = (row["id"], created)

    for dup_id, original_id in duplicates:
        conn.execute(
            "UPDATE leads SET duplicate_of = ?, status = 'duplicate' WHERE id = ?", (original_id, dup_id)
        )
        _log_change(conn, dup_id, "duplicate_of", None, original_id, "retry of the same submission", "v1")

    # Only originals get the idempotency key, so the unique index can be built.
    conn.execute(
        "UPDATE leads SET dedupe_key = 'sub:' || submission_id "
        "WHERE submission_id IS NOT NULL AND duplicate_of IS NULL AND dedupe_key IS NULL"
    )
    report["duplicates_marked"] = len(duplicates)
    report["duplicate_ids"] = [d for d, _ in duplicates]


def _v1_fix_after_hours(conn: sqlite3.Connection, report: Dict) -> None:
    changed = 0
    for row in conn.execute("SELECT id, created_at, after_hours FROM leads").fetchall():
        correct = int(not is_business_hours(from_db_timestamp(row["created_at"])))
        if correct != row["after_hours"]:
            conn.execute("UPDATE leads SET after_hours = ? WHERE id = ?", (correct, row["id"]))
            _log_change(
                conn, row["id"], "after_hours", row["after_hours"], correct,
                "recomputed in America/Chicago (was computed on the server's UTC clock)", "v1",
            )
            changed += 1
    report["after_hours_fixed"] = changed


def _v1_fix_urgency(conn: sqlite3.Connection, report: Dict) -> None:
    raised: List[int] = []
    normalized = 0
    for row in conn.execute("SELECT id, message, urgency FROM leads").fetchall():
        old = row["urgency"]
        new = (old or "").strip().lower()
        reason = None
        if new not in URGENCY_LEVELS:
            new, reason = "soon", f"unknown urgency {old!r}"
        elif new != old:
            reason = "normalized case"
        match = emergency_signal(row["message"])
        if match and new != "emergency":
            new, reason = "emergency", f"emergency safety net matched {match!r}"
        if new != old:
            review = 1 if new == "emergency" or reason.startswith("unknown") else 0
            conn.execute(
                "UPDATE leads SET urgency = ?, needs_review = MAX(needs_review, ?) WHERE id = ?",
                (new, review, row["id"]),
            )
            _log_change(conn, row["id"], "urgency", old, new, reason, "v1")
            if new == "emergency":
                raised.append(row["id"])
            else:
                normalized += 1
    conn.execute("UPDATE leads SET triage_source = 'legacy' WHERE triage_source IS NULL")
    report["urgency_raised_to_emergency"] = raised
    report["urgency_normalized"] = normalized


def migration_v1(conn: sqlite3.Connection, report: Dict) -> None:
    _v1_schema(conn)
    _v1_mark_duplicates(conn, report)
    _v1_fix_after_hours(conn, report)
    _v1_fix_urgency(conn, report)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_dedupe_key ON leads(dedupe_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_leads_created_at ON leads(created_at)")


def migration_v2(conn: sqlite3.Connection, report: Dict) -> None:
    """Night emergency alerts. One row per (lead, recipient): never alert twice."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS alerts (
               id          INTEGER PRIMARY KEY AUTOINCREMENT,
               lead_id     INTEGER NOT NULL REFERENCES leads(id),
               recipient   TEXT NOT NULL,
               role        TEXT NOT NULL,        -- dispatcher | overnight
               body        TEXT NOT NULL,
               status      TEXT NOT NULL,        -- sending | sent | failed
               error       TEXT,
               created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
               sent_at     TEXT,
               UNIQUE (lead_id, recipient)
           )"""
    )


MIGRATIONS: List[Tuple[int, str, Callable[[sqlite3.Connection, Dict], None]]] = [
    (1, "idempotent webhook + data repair", migration_v1),
    (2, "night emergency alerts", migration_v2),
]
LATEST_VERSION = MIGRATIONS[-1][0]


def current_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection, db_path: Optional[str] = None, backup: bool = True) -> Dict:
    """Bring the database to LATEST_VERSION. Returns a report of what changed."""
    from app.db import backup_db

    report: Dict = {"from_version": current_version(conn), "backup": None}
    pending = [m for m in MIGRATIONS if m[0] > report["from_version"]]
    if not pending:
        report["to_version"] = report["from_version"]
        return report

    has_leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] > 0
    if backup and has_leads and db_path and db_path != ":memory:":
        report["backup"] = backup_db(conn, db_path, f"pre-v{LATEST_VERSION}")
        logger.info("Backed up database to %s", report["backup"])

    previous_isolation = conn.isolation_level
    conn.isolation_level = None  # manage the transaction explicitly
    try:
        for version, name, fn in pending:
            conn.execute("BEGIN IMMEDIATE")
            try:
                fn(conn, report)
                conn.execute(f"PRAGMA user_version = {version}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                logger.exception("Migration v%s (%s) failed; rolled back", version, name)
                raise
            logger.info("Applied migration v%s: %s", version, name)
    finally:
        conn.isolation_level = previous_isolation

    report["to_version"] = current_version(conn)
    report["lead_count"] = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    report["urgency_counts"] = dict(
        Counter(r[0] for r in conn.execute("SELECT urgency FROM leads WHERE duplicate_of IS NULL"))
    )
    return report
