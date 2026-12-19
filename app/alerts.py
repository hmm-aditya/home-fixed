"""Night emergency alert (Subtask B).

When an emergency lead comes in outside business hours, text the dispatcher
(Rosa) right away, so she can decide which tech to send. See SPEC.md for why it
goes to Rosa and not straight to a tech.
"""

import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Optional, Tuple

from app.config import settings
from app.db import connect
from app.hours import from_db_timestamp, to_business_time
from app.sms import send_sms
from app.triage_rules import mentions_gas

logger = logging.getLogger(__name__)

MAX_ALERT_CHARS = 306  # two SMS segments

_SEWAGE = re.compile(r"\b(sewage|sewer|main line|aguas negras)\b", re.IGNORECASE)


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def is_overnight(local: datetime) -> bool:
    start, end = settings.alert_overnight_start_hour, settings.business_open_hour
    if start <= end:
        return start <= local.hour < end
    return local.hour >= start or local.hour < end


def pick_recipient(when: datetime) -> Optional[Tuple[str, str]]:
    """(phone, role) of who should get the alert, or None if nobody is configured."""
    local = to_business_time(when)
    dispatcher = settings.alert_dispatcher_phone.strip()
    overnight = settings.alert_overnight_phone.strip()
    if overnight and is_overnight(local):
        return overnight, "overnight"
    if dispatcher:
        return dispatcher, "dispatcher"
    if overnight:
        return overnight, "overnight"
    return None


def format_alert(lead, local: datetime) -> str:
    when = local.strftime("%a %-I:%M %p")
    where = f", {lead['address']}" if lead["address"] else ""
    head = f"URGENT Brightline lead #{lead['id']} ({when}): {lead['name'] or 'Unknown'}{where}. "
    tail = f" Call: {lead['phone'] or lead['email'] or 'no contact given'}"
    room = MAX_ALERT_CHARS - len(head) - len(tail) - 2
    text = " ".join((lead["summary"] or lead["message"] or "").split())
    if len(text) > room:
        text = text[: max(room - 1, 0)].rstrip() + "…"
    return f'{head}"{text}"{tail}'


def emergency_customer_reply(name: Optional[str], message: str) -> str:
    first = (name or "").split()[0] if (name or "").split() else "there"
    reply = (
        f"Thanks {first}, Brightline Plumbing here. We got your message and have alerted our "
        "on-call team. Someone will call you as soon as possible."
    )
    if mentions_gas(message):
        return reply + " If you smell gas, leave the house now and call 911."
    if _SEWAGE.search(message or ""):
        return reply + " Until then, please don't run water or flush toilets."
    return reply + " If you can, shut off your main water valve."


def maybe_alert_on_call(lead_id: int) -> bool:
    """Alert the dispatcher if this is an after-hours emergency. Returns True if
    an alert was sent (now or earlier) for this lead."""
    with connect() as conn:
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if lead is None or lead["urgency"] != "emergency" or not lead["after_hours"] or lead["duplicate_of"]:
        return False

    received_local = to_business_time(from_db_timestamp(lead["created_at"]))
    recipient = pick_recipient(received_local)
    if recipient is None:
        logger.error("After-hours emergency lead %s but no alert number is configured", lead_id)
        with connect() as conn:
            conn.execute("UPDATE leads SET needs_review = 1 WHERE id = ?", (lead_id,))
        return False
    phone, role = recipient
    body = format_alert(lead, received_local)

    # Claim the alert first: a second attempt for the same lead hits UNIQUE and stops.
    with connect() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO alerts (lead_id, recipient, role, body, status) VALUES (?, ?, ?, ?, 'sending')",
                (lead_id, phone, role, body),
            )
            alert_id = cur.lastrowid
        except sqlite3.IntegrityError:
            existing = conn.execute(
                "SELECT status FROM alerts WHERE lead_id = ? AND recipient = ?", (lead_id, phone)
            ).fetchone()
            return existing is not None and existing["status"] == "sent"

    try:
        ok = bool(send_sms(phone, body))
        error = None if ok else "send_sms returned False"
    except Exception as exc:
        logger.exception("Alert for lead %s to %s failed", lead_id, role)
        ok, error = False, repr(exc)[:500]

    with connect() as conn:
        conn.execute(
            "UPDATE alerts SET status = ?, error = ?, sent_at = ? WHERE id = ?",
            ("sent" if ok else "failed", error, _now_utc() if ok else None, alert_id),
        )
        if not ok:
            conn.execute("UPDATE leads SET needs_review = 1 WHERE id = ?", (lead_id,))
    if ok:
        logger.info("Night emergency alert for lead %s sent to %s", lead_id, role)
    return ok
