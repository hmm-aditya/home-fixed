"""Night emergency alert (Subtask B)."""

import dataclasses
from datetime import datetime, timezone

import pytest

from conftest import sent_messages

ROSA = "+15125550001"
OVERNIGHT = "+15125550002"
CUSTOMER = "+15125550100"

MODULES = ("app.config", "app.db", "app.llm", "app.sms", "app.hours", "app.leads", "app.alerts", "app.main")


def _use(monkeypatch, client, **overrides):
    new = dataclasses.replace(client.settings, **overrides)
    for module in MODULES:
        monkeypatch.setattr(f"{module}.settings", new, raising=False)
    client.settings = new


@pytest.fixture()
def rosa(client, monkeypatch):
    _use(monkeypatch, client, alert_dispatcher_phone=ROSA)
    return client


def submit(message, at_utc, submission_id="sub_1", name="Linda Morales"):
    """Receive a lead as if it arrived at `at_utc`, then process it."""
    from app.db import connect
    from app.leads import process_lead, receive_submission

    lead_id, is_new = receive_submission(
        {
            "submission_id": submission_id,
            "fields": {
                "name": name,
                "phone": CUSTOMER,
                "address": "2214 Elm St, Austin, TX",
                "message": message,
            },
        }
    )
    if is_new:
        with connect() as conn:
            conn.execute(
                "UPDATE leads SET created_at = ? WHERE id = ?",
                (at_utc.strftime("%Y-%m-%d %H:%M:%S"), lead_id),
            )
        process_lead(lead_id)
    return lead_id


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


# Tuesday Nov 17 2026, 9:42pm in Austin (CST, UTC-6)
TUESDAY_NIGHT = utc(2026, 11, 18, 3, 42)
# Wednesday Nov 18 2026, 2:15am in Austin
WEDNESDAY_2AM = utc(2026, 11, 18, 8, 15)
# Tuesday Nov 17 2026, 10:30am in Austin
TUESDAY_MORNING = utc(2026, 11, 17, 16, 30)
# Saturday Nov 21 2026, 1pm in Austin
SATURDAY_AFTERNOON = utc(2026, 11, 21, 19, 0)

BURST = "Pipe burst in the attic, water coming through the light fixture!"
DRIP = "Kitchen faucet has a slow drip, keeps me up at night. No rush."


def _to(client, number):
    return [m for m in sent_messages(client) if m["to"] == number]


def test_night_emergency_alerts_rosa_once(rosa):
    submit(BURST, TUESDAY_NIGHT)

    alerts = _to(rosa, ROSA)
    assert len(alerts) == 1
    assert "URGENT" in alerts[0]["body"]
    assert "Linda Morales" in alerts[0]["body"]
    assert CUSTOMER in alerts[0]["body"]
    assert "Tue 9:42 PM" in alerts[0]["body"]

    customer = _to(rosa, CUSTOMER)
    assert len(customer) == 1
    assert "alerted our on-call team" in customer[0]["body"]
    assert "tomorrow" not in customer[0]["body"]


def test_drippy_faucet_at_night_does_not_alert(rosa):
    submit(DRIP, TUESDAY_NIGHT)
    assert _to(rosa, ROSA) == []
    assert "closed right now" in _to(rosa, CUSTOMER)[0]["body"]


def test_leaky_hose_bib_does_not_alert(rosa):
    # The one that woke Danny up.
    submit("Leaky hose bib on the side of the house, dripping a little.", TUESDAY_NIGHT)
    assert _to(rosa, ROSA) == []


def test_business_hours_emergency_does_not_text_rosa(rosa):
    submit(BURST, TUESDAY_MORNING)
    assert _to(rosa, ROSA) == []


def test_weekend_daytime_counts_as_after_hours(rosa):
    submit(BURST, SATURDAY_AFTERNOON)
    assert len(_to(rosa, ROSA)) == 1


def test_overnight_goes_to_overnight_number_when_set(rosa, monkeypatch):
    _use(monkeypatch, rosa, alert_overnight_phone=OVERNIGHT)
    submit(BURST, WEDNESDAY_2AM, submission_id="sub_2am")
    submit(BURST, TUESDAY_NIGHT, submission_id="sub_9pm")
    assert len(_to(rosa, OVERNIGHT)) == 1  # 2am
    assert len(_to(rosa, ROSA)) == 1  # 9:42pm


def test_overnight_falls_back_to_rosa(rosa):
    submit(BURST, WEDNESDAY_2AM)
    assert len(_to(rosa, ROSA)) == 1


def test_no_number_configured_means_no_false_promise(client):
    lead_id = submit(BURST, TUESDAY_NIGHT)
    body = _to(client, CUSTOMER)[0]["body"]
    assert "alerted" not in body
    assert "closed right now" in body
    lead = [x for x in client.get("/leads").json() if x["id"] == lead_id][0]
    assert lead["needs_review"] == 1


def test_failed_alert_falls_back_and_flags(rosa, monkeypatch):
    import app.alerts
    from app.db import connect

    def fail(to, body):
        raise RuntimeError("twilio down")

    monkeypatch.setattr(app.alerts, "send_sms", fail)
    lead_id = submit(BURST, TUESDAY_NIGHT)

    assert "alerted" not in _to(rosa, CUSTOMER)[0]["body"]
    with connect() as conn:
        alert = conn.execute("SELECT status FROM alerts WHERE lead_id = ?", (lead_id,)).fetchone()
        lead = conn.execute("SELECT needs_review FROM leads WHERE id = ?", (lead_id,)).fetchone()
    assert alert["status"] == "failed"
    assert lead["needs_review"] == 1


def test_alert_is_sent_once_even_if_called_again(rosa):
    from app.alerts import maybe_alert_on_call

    lead_id = submit(BURST, TUESDAY_NIGHT)
    assert maybe_alert_on_call(lead_id) is True
    assert len(_to(rosa, ROSA)) == 1


def test_form_builder_retries_send_one_alert(rosa):
    for _ in range(3):
        submit(BURST, TUESDAY_NIGHT, submission_id="sub_retry")
    assert len(_to(rosa, ROSA)) == 1
    assert len(_to(rosa, CUSTOMER)) == 1


def test_gas_leak_gets_safety_line(rosa):
    submit("Gas smell near the water heater.", TUESDAY_NIGHT)
    assert "leave the house now and call 911" in _to(rosa, CUSTOMER)[0]["body"]


def test_spanish_emergency_alerts(rosa):
    submit("Se reventó una tubería en el garaje y hay agua por todas partes.", TUESDAY_NIGHT)
    assert len(_to(rosa, ROSA)) == 1


def test_alert_fits_two_sms_segments(rosa):
    submit("Water coming through the ceiling! " + "Please hurry. " * 60, TUESDAY_NIGHT)
    assert len(_to(rosa, ROSA)[0]["body"]) <= 306


def test_after_hours_reply_says_monday_on_friday_night(client):
    # Friday Nov 20, 7pm Austin: the office reopens Monday, not "tomorrow".
    submit(DRIP, utc(2026, 11, 21, 1, 0))
    assert "Monday morning" in _to(client, CUSTOMER)[0]["body"]
