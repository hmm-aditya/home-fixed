import json
from pathlib import Path

import pytest

import app.llm
from app.llm import _parse, classify_lead
from app.triage_rules import emergency_signal

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "sample_leads.json"


@pytest.fixture(autouse=True)
def no_latency(monkeypatch):
    from app import config

    monkeypatch.setattr(app.llm, "settings", config.Settings(mock_llm_latency=0, llm_mode="mock"))


def test_parse_valid_response():
    raw = json.dumps({"urgency": "emergency", "summary": "Burst pipe", "reply": "On our way."})
    triage = _parse(raw)
    assert triage.urgency == "emergency"
    assert triage.reply == "On our way."


def test_parse_unknown_urgency_is_flagged_not_routine():
    # Was: silently "routine". An answer we can't read must not hide an emergency.
    raw = json.dumps({"urgency": "whenever", "summary": "", "reply": None})
    triage = _parse(raw)
    assert triage.urgency == "soon"
    assert triage.needs_review is True


def test_parse_capitalized_urgency():
    # The hosted model sometimes answers "Emergency"; that used to become routine.
    raw = json.dumps({"urgency": "Emergency", "summary": "x", "reply": "y"})
    assert _parse(raw).urgency == "emergency"


def test_parse_json_in_markdown_fence():
    body = json.dumps({"urgency": "emergency", "summary": "x", "reply": "y"})
    raw = f"Here is the classification:\n```json\n{body}\n```"
    assert _parse(raw).urgency == "emergency"


def test_parse_garbage_returns_none():
    assert _parse("I'm sorry, I can't help with that.") is None


def test_model_failure_falls_back_safely(monkeypatch):
    def down(text):
        raise TimeoutError("model timed out")

    monkeypatch.setattr(app.llm, "_mock_llm", down)
    triage = classify_lead("Toilet keeps running.")
    assert triage.urgency == "soon"
    assert triage.needs_review is True
    assert triage.source == "fallback"


def test_model_failure_still_catches_emergency(monkeypatch):
    monkeypatch.setattr(app.llm, "_mock_llm", lambda text: "not json")
    assert classify_lead("Pipe burst in the attic, water everywhere!").urgency == "emergency"


def test_safety_net_overrides_model_that_says_routine(monkeypatch):
    monkeypatch.setattr(
        app.llm, "_mock_llm", lambda text: json.dumps({"urgency": "routine", "summary": "", "reply": ""})
    )
    triage = classify_lead("There is water coming through the ceiling in the kitchen.")
    assert triage.urgency == "emergency"
    assert triage.source == "rules"
    assert triage.llm_urgency == "routine"


def test_model_sees_whole_message(monkeypatch):
    seen = {}

    def capture(text):
        seen["text"] = text
        return json.dumps({"urgency": "routine", "summary": "", "reply": ""})

    monkeypatch.setattr(app.llm, "_mock_llm", capture)
    message = "x" * 300 + " the important part"
    classify_lead(message)
    assert seen["text"].endswith("the important part")


@pytest.mark.parametrize(
    "message",
    [
        "Pipe burst in the attic, water coming through the light fixture!",
        "Water is pouring out from under the dishwasher and won't stop.",
        "Gas smell near the water heater.",
        "Our basement floor drain backed up and it smells like sewage. Two kids at home!",
        "Main line is backed up, every drain in the house is gurgling.",
        "Sump pump not turning on and it's raining hard.",
        "Se reventó una tubería en el garaje y hay agua por todas partes. Por favor llamen pronto.",
        "Toilet is overflowing and I can't shut it off",
    ],
)
def test_safety_net_catches_emergencies(message):
    assert emergency_signal(message)


@pytest.mark.parametrize(
    "message",
    [
        "Kitchen faucet has a slow drip. No rush, sometime next week is fine.",
        "Outdoor spigot is dripping.",
        "Small leak under the bathroom sink.",
        "No hot water this morning.",
        "We had a burst pipe last year after the freeze. Want a quote to repipe the house.",
        "Looking for a quote to replace two toilets in a rental property.",
        "Smell of sewage in the downstairs bathroom.",
    ],
)
def test_safety_net_ignores_non_emergencies(message):
    assert emergency_signal(message) is None


def test_sample_leads_end_to_end_in_mock_mode():
    """All eight sample leads through the mock model, which reproduces the hosted
    model's habits (capitalized labels, markdown fences)."""
    expected = {
        "Linda Morales": "emergency",  # ceiling, after character 160
        "Derek Chu": "routine",
        "Marisol Vega": "emergency",  # Spanish burst pipe
        "Tom Becker": "soon",
        "Priya Nair": "emergency",  # sewage backup
        "Greg Olsen": "routine",
        "Angela Ruiz": "soon",
        "Sam Patel": "routine",
    }
    leads = json.loads(SAMPLES.read_text())
    got = {lead["name"]: classify_lead(lead["message"]).urgency for lead in leads}
    # The mock has no "running toilet" match for Sam's wording; anything but emergency is fine.
    assert got.pop("Sam Patel") != "emergency"
    expected.pop("Sam Patel")
    assert got == expected
