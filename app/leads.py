import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Optional, Tuple

from app.alerts import emergency_customer_reply, maybe_alert_on_call
from app.config import settings
from app.db import connect
from app.hours import from_db_timestamp, is_business_hours, next_opening_phrase
from app.llm import Triage, classify_lead
from app.sms import send_sms

logger = logging.getLogger(__name__)

AFTER_HOURS_REPLY = (
    "Thanks {name}! Brightline Plumbing here. Our office is closed right now, "
    "but we got your message and will call you first thing {when}."
)
DEFAULT_REPLY = "Thanks {name}! Brightline Plumbing here. We got your message and will reach out shortly."


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def normalize_phone(raw: Optional[str]) -> str:
    """Best effort E.164 for US numbers: '(512) 555-0190' -> '+15125550190'.

    Anything we can't confidently normalize is stored as typed, so we never lose it.
    """
    raw = (raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return raw


def first_name(name: Optional[str]) -> str:
    parts = (name or "").split()
    return parts[0] if parts else "there"


def build_reply(name: str, triage: Triage, after_hours: bool, received_at: Optional[datetime] = None) -> str:
    who = first_name(name)
    if after_hours:
        return AFTER_HOURS_REPLY.format(name=who, when=next_opening_phrase(received_at))
    reply = (triage.reply or "").strip()
    if not reply:
        return DEFAULT_REPLY.format(name=who)
    return reply[: settings.max_reply_chars]


def dedupe_key_for(payload: dict) -> str:
    """One key per form submission, identical across the form builder's retries.

    The old key was a hash of the raw request body, but every retry carries a new
    `delivered_at`, so retries never matched and each one sent another text.
    """
    submission_id = payload.get("submission_id")
    if submission_id:
        return f"sub:{submission_id}"
    # Unsigned dashboard test submissions may have no id: use the content.
    fields = payload.get("fields") or {}
    canonical = json.dumps(
        {"form_id": payload.get("form_id"), "submitted_at": payload.get("submitted_at"), "fields": fields},
        sort_keys=True,
    )
    return "body:" + hashlib.sha256(canonical.encode()).hexdigest()


def receive_submission(payload: dict) -> Tuple[int, bool]:
    """Save the lead before doing anything slow. Returns (lead_id, is_new).

    The unique index on dedupe_key makes this safe even when two retries arrive
    at the same moment: exactly one insert wins.
    """
    fields = payload.get("fields") or {}
    key = dedupe_key_for(payload)
    values = (
        payload.get("submission_id"),
        key,
        (fields.get("name") or "").strip(),
        normalize_phone(fields.get("phone")),
        (fields.get("email") or "").strip(),  # optional on the form; used to 500 and lose the lead
        (fields.get("address") or "").strip() or None,
        (fields.get("message") or "").strip(),
    )
    with connect() as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO leads (submission_id, dedupe_key, name, phone, email, address, message,
                                   urgency, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'received')
                """,
                values,
            )
            return cur.lastrowid, True
        except sqlite3.IntegrityError:
            row = conn.execute("SELECT id FROM leads WHERE dedupe_key = ?", (key,)).fetchone()
            if row is None:
                raise
            return row["id"], False


def process_lead(lead_id: int) -> None:
    """Classify, save, text the customer. Runs after the webhook has answered.

    Runs once per lead (only for a new insert), so the customer gets one text.
    Any failure leaves the lead saved and flagged for review instead of lost.
    """
    with connect() as conn:
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if lead is None or lead["status"] != "received":
        return

    try:
        received_at = from_db_timestamp(lead["created_at"])
        triage = classify_lead(lead["message"])
        # After-hours is about when the customer wrote, not when we got to it.
        after_hours = not is_business_hours(received_at)

        with connect() as conn:
            conn.execute(
                """UPDATE leads SET urgency = ?, summary = ?, after_hours = ?, triage_source = ?,
                                    needs_review = ?, status = 'processed', processed_at = ?
                   WHERE id = ?""",
                (triage.urgency, triage.summary, int(after_hours), triage.source,
                 int(triage.needs_review), _now_utc(), lead_id),
            )

        # Night emergency: alert the dispatcher first, then tell the customer
        # someone has been alerted (only if that is actually true).
        alert_sent = maybe_alert_on_call(lead_id)
        _send_customer_reply(lead, triage, after_hours, received_at, alert_sent)
    except Exception as exc:
        logger.exception("Processing lead %s failed", lead_id)
        with connect() as conn:
            conn.execute(
                "UPDATE leads SET status = 'failed', needs_review = 1, error = ? WHERE id = ?",
                (repr(exc)[:500], lead_id),
            )


def _send_customer_reply(lead, triage: Triage, after_hours: bool, received_at: datetime, alert_sent: bool) -> None:
    phone = lead["phone"]
    if not phone:
        status = "skipped"
    else:
        if alert_sent:
            body = emergency_customer_reply(lead["name"], lead["message"])
        else:
            body = build_reply(lead["name"], triage, after_hours, received_at)
        try:
            status = "sent" if send_sms(phone, body) else "failed"
        except Exception:
            logger.exception("SMS to lead %s failed", lead["id"])
            status = "failed"
    with connect() as conn:
        conn.execute(
            "UPDATE leads SET reply_status = ?, reply_sent_at = ?, "
            "needs_review = CASE WHEN ? = 'failed' THEN 1 ELSE needs_review END WHERE id = ?",
            (status, _now_utc() if status == "sent" else None, status, lead["id"]),
        )


def handle_submission(payload: dict) -> dict:
    """Synchronous version (receive + process), used by scripts."""
    lead_id, is_new = receive_submission(payload)
    if not is_new:
        return {"status": "duplicate", "lead_id": lead_id}
    process_lead(lead_id)
    return {"status": "ok", "lead_id": lead_id}
