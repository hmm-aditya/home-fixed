"""Apply the schema and data migrations to a Brightline database, safely.

    python scripts/migrate_db.py data/working.db --dry-run   # migrate a temp copy, show the report
    python scripts/migrate_db.py data/working.db             # backup, then migrate in place

What it does (see app/migrations.py):
  1. Takes a consistent backup (<db>.pre-vN-<timestamp>.bak) before changing anything.
  2. Runs each migration in its own transaction (all or nothing).
  3. Marks retry duplicates with duplicate_of (nothing is deleted).
  4. Recomputes after_hours in Austin time.
  5. Normalizes urgency labels and raises missed emergencies, flagging them needs_review.
  6. Records every old value in lead_changes.
  7. Verifies no lead was lost and prints the follow-up list.

Safe to run twice: a database already at the latest version is left alone.
The service also runs pending migrations at startup (with the same backup), so
deploying the new code without this script is not destructive, but run this
first so you see the report.
"""

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.hours import from_db_timestamp, to_business_time  # noqa: E402
from app.migrations import LATEST_VERSION, current_version, migrate  # noqa: E402


def _lead_fingerprint(conn):
    return conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(LENGTH(message)), 0), COALESCE(MAX(id), 0) FROM leads"
    ).fetchone()


def run(db_path: str, dry_run: bool) -> int:
    source = Path(db_path)
    if not source.exists():
        print(f"No database at {source}")
        return 1

    target = source
    if dry_run:
        tmpdir = Path(tempfile.mkdtemp(prefix="brightline-dryrun-"))
        target = tmpdir / source.name
        shutil.copy2(source, target)
        print(f"Dry run on a copy: {target}")

    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    try:
        before = _lead_fingerprint(conn)
        print(f"Schema version {current_version(conn)} -> {LATEST_VERSION}; {before[0]} leads")
        report = migrate(conn, str(target), backup=not dry_run)
        after = _lead_fingerprint(conn)

        if tuple(before) != tuple(after):
            print(f"!! Lead count/content changed: {tuple(before)} -> {tuple(after)}")
            return 2
        print(f"Verified: still {after[0]} leads, messages unchanged.")

        if report.get("backup"):
            print(f"Backup: {report['backup']}")
        if report["from_version"] == report["to_version"]:
            print("Already up to date; nothing changed.")
            return 0

        summary = {k: v for k, v in report.items() if k not in ("duplicate_ids", "urgency_raised_to_emergency")}
        print(json.dumps(summary, indent=2))
        print(f"Duplicate rows marked (kept, hidden from /leads): {report.get('duplicate_ids')}")

        raised = report.get("urgency_raised_to_emergency", [])
        if raised:
            marks = ",".join("?" * len(raised))
            rows = conn.execute(
                f"SELECT id, name, phone, message, created_at, after_hours, duplicate_of FROM leads "
                f"WHERE id IN ({marks}) AND duplicate_of IS NULL ORDER BY id",
                raised,
            ).fetchall()
            print(f"\nMissed emergencies to follow up on ({len(rows)} leads, flagged needs_review):")
            for r in rows:
                local = to_business_time(from_db_timestamp(r["created_at"])).strftime("%a %b %d %I:%M %p")
                when = "after hours" if r["after_hours"] else "business hours"
                print(f"  #{r['id']:>3} {local} ({when}) {r['name']} {r['phone']}: {r['message']}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("db", help="path to the SQLite database")
    parser.add_argument("--dry-run", action="store_true", help="migrate a temporary copy and report only")
    args = parser.parse_args()
    sys.exit(run(args.db, args.dry_run))
