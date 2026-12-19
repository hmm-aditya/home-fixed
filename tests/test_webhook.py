import json
import threading

from conftest import sent_messages


def _payload(submission_id="sub_test123", delivered_at="2026-11-17T15:00:01+00:00", **fields):
    base = {
        "name": "Jane Doe",
        "phone": "+15125550100",
        "email": "jane@example.com",
        "address": "1 Main St, Austin, TX",
        "message": "Dripping faucet in the kitchen.",
    }
    base.update(fields)
    return {
        "submission_id": submission_id,
        "form_id": "contact-v2",
        "submitted_at": "2026-11-17T15:00:00+00:00",
        "delivered_at": delivered_at,
        "fields": base,
    }


def test_health(client):
    assert client.get("/health").json() == {"ok": True}


def test_new_lead_is_saved_and_texted(client):
    resp = client.post("/webhooks/form", content=json.dumps(_payload()))
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    leads = client.get("/leads").json()
    assert len(leads) == 1
    assert leads[0]["phone"] == "+15125550100"
    assert leads[0]["status"] == "processed"
    assert leads[0]["reply_status"] == "sent"

    assert len(sent_messages(client)) == 1


def test_duplicate_delivery_is_ignored(client):
    body = json.dumps(_payload())
    client.post("/webhooks/form", content=body)
    resp = client.post("/webhooks/form", content=body)
    assert resp.json()["status"] == "duplicate"

    assert len(sent_messages(client)) == 1


def test_form_builder_retry_sends_one_text(client):
    """The real retry: same submission_id, new delivered_at, so a different body.

    The old code hashed the raw body, so each retry looked new and texted again.
    """
    for attempt in range(3):
        client.post(
            "/webhooks/form",
            content=json.dumps(_payload(delivered_at=f"2026-11-17T15:00:0{attempt + 1}+00:00")),
        )

    assert len(client.get("/leads").json()) == 1
    assert len(sent_messages(client)) == 1


def test_simultaneous_retries_create_one_lead(client):
    """Two deliveries racing each other must still produce one lead."""
    from app.leads import receive_submission

    results = []

    def deliver(i):
        results.append(receive_submission(_payload(delivered_at=f"2026-11-17T15:00:0{i}+00:00")))

    threads = [threading.Thread(target=deliver, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(1 for _, is_new in results if is_new) == 1
    assert len({lead_id for lead_id, _ in results}) == 1


def test_different_submissions_are_separate_leads(client):
    client.post("/webhooks/form", content=json.dumps(_payload(submission_id="sub_a")))
    client.post("/webhooks/form", content=json.dumps(_payload(submission_id="sub_b")))
    assert len(client.get("/leads").json()) == 2
    assert len(sent_messages(client)) == 2


def test_webhook_answers_before_slow_model(client, monkeypatch):
    """The lead is stored before classification, so a slow or crashing model can't lose it."""
    import app.leads

    def boom(message):
        raise RuntimeError("model down")

    monkeypatch.setattr(app.leads, "classify_lead", boom)
    resp = client.post("/webhooks/form", content=json.dumps(_payload()))
    assert resp.status_code == 200

    lead = client.get("/leads").json()[0]
    assert lead["message"] == "Dripping faucet in the kitchen."
    assert lead["status"] == "failed"
    assert lead["needs_review"] == 1


def test_missing_email_does_not_lose_the_lead(client):
    """Email is optional on the form. The old code hit NOT NULL, returned 500,
    and the form builder retried: 3 texts, no lead saved."""
    payload = _payload()
    del payload["fields"]["email"]
    for attempt in range(3):
        payload["delivered_at"] = f"2026-11-17T15:00:0{attempt}+00:00"
        resp = client.post("/webhooks/form", content=json.dumps(payload))
        assert resp.status_code == 200

    leads = client.get("/leads").json()
    assert len(leads) == 1
    assert leads[0]["email"] == ""
    assert len(sent_messages(client)) == 1


def test_phone_is_normalized(client):
    client.post("/webhooks/form", content=json.dumps(_payload(phone="(512) 555-0190")))
    assert client.get("/leads").json()[0]["phone"] == "+15125550190"
    assert sent_messages(client)[0]["to"] == "+15125550190"


def test_sms_failure_keeps_lead_and_flags_it(client, monkeypatch):
    import app.leads

    def fail(to, body):
        raise RuntimeError("twilio down")

    monkeypatch.setattr(app.leads, "send_sms", fail)
    client.post("/webhooks/form", content=json.dumps(_payload()))
    lead = client.get("/leads").json()[0]
    assert lead["reply_status"] == "failed"
    assert lead["needs_review"] == 1


def test_emergency_in_long_message_is_tagged_emergency(client):
    """Linda's message from the sample leads: the emergency is after character 160."""
    message = (
        "Hi, my name is Linda and we moved into the house on Elm about two years ago, your guys did our "
        "water heater back then and were great. I'm writing because there is water coming through the "
        "ceiling in the kitchen right under the upstairs bathroom and it's getting worse. Can someone come today?"
    )
    client.post("/webhooks/form", content=json.dumps(_payload(message=message)))
    assert client.get("/leads").json()[0]["urgency"] == "emergency"


def test_bad_signature_rejected(client):
    resp = client.post(
        "/webhooks/form",
        content=json.dumps(_payload()),
        headers={"X-Form-Signature": "not-a-real-signature"},
    )
    assert resp.status_code == 401


def test_invalid_json_is_400_not_500(client):
    resp = client.post("/webhooks/form", content=b"not json")
    assert resp.status_code == 400
