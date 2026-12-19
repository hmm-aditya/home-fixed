import hashlib
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from app.config import settings
from app.triage_rules import emergency_signal

logger = logging.getLogger(__name__)

URGENCY_LEVELS = ("emergency", "soon", "routine")
# Used when we can't trust the model's answer. Not "routine": that is how a
# flooded kitchen ended up waiting until the next morning.
FALLBACK_URGENCY = "soon"

PROMPT = """You triage website leads for Brightline Plumbing in Austin, TX.

Classify the customer's message into exactly one urgency level:
- "emergency": active damage or a safety risk happening now that can't wait until the next business day.
  Examples: burst pipe, water coming through a ceiling or wall, water that won't stop, flooding,
  sewage backing up into the house, gas smell, sump pump failing during rain, no water at all.
- "soon": a real problem that should be handled within a day or two but is not causing damage right now.
  Examples: no hot water, a contained leak (bucket under it), a clogged toilet, water heater leaking a little,
  only one drain backed up.
- "routine": no time pressure. Examples: dripping faucet, running toilet, quotes, remodels,
  inspections, installs, low water pressure.

Judge what is happening now, not words alone ("we had a burst pipe last year, want a quote" is routine).
The message may be in Spanish or another language.

Reply with ONLY a JSON object, no other text:
{{"urgency": "emergency|soon|routine",
  "summary": "one line for the dispatcher, in English",
  "reply": "a short, friendly SMS to the customer, under 300 characters, in the customer's language. Do not promise a specific arrival time or price."}}

Customer message:
<<<
{message}
>>>
"""


@dataclass
class Triage:
    urgency: str
    summary: str
    reply: Optional[str]
    # True when the model's answer could not be used as-is and a person should look.
    needs_review: bool = False
    # Which part made the final call: "llm", "rules" (safety net raised it) or "fallback".
    source: str = "llm"
    # What the model said before the safety net, for the classifier eval and debugging.
    llm_urgency: Optional[str] = None
    rule_match: Optional[str] = None


def classify_lead(message: str) -> Triage:
    # Send the whole message. The old code cut it to 160 characters (one SMS),
    # so "water coming through the ceiling" at the end of a long message was
    # never seen by the model.
    text = (message or "").strip()[: settings.max_llm_input_chars]
    prompt = PROMPT.format(message=text)

    triage: Optional[Triage]
    try:
        if settings.llm_mode == "openai_compat":
            raw = _call_openai_compat(prompt)
        elif settings.llm_mode == "anthropic":
            raw = _call_anthropic(prompt)
        else:
            raw = _mock_llm(text)
        triage = _parse(raw)
    except Exception:  # network errors, timeouts, 4xx/5xx: never lose the lead over this
        logger.exception("LLM call failed; falling back to rules")
        triage = None

    if triage is None:
        triage = Triage(
            urgency=FALLBACK_URGENCY,
            summary=text[:80],
            reply=None,
            needs_review=True,
            source="fallback",
        )
    match = emergency_signal(text)
    triage.rule_match = match
    if match and triage.urgency != "emergency":
        logger.warning("Safety net raised urgency %s -> emergency (matched %r)", triage.urgency, match)
        triage.urgency = "emergency"
        triage.source = "rules"
    return triage


def _extract_json(raw: str) -> Optional[dict]:
    """Models often wrap JSON in ```json fences or add a sentence before it."""
    if not raw:
        return None
    candidates = [raw.strip()]
    fenced = re.search(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        candidates.append(fenced.group(1).strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start : end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _parse(raw: str) -> Optional[Triage]:
    """Parse the model output. Returns None if it is unusable."""
    data = _extract_json(raw)
    if data is None:
        logger.warning("Could not parse LLM response: %r", (raw or "")[:200])
        return None

    urgency = str(data.get("urgency", "")).strip().lower()
    summary = str(data.get("summary") or "").strip()
    reply = data.get("reply")
    reply = str(reply).strip() if reply else None

    if urgency not in URGENCY_LEVELS:
        logger.warning("LLM returned unknown urgency %r", data.get("urgency"))
        return Triage(
            urgency=FALLBACK_URGENCY,
            summary=summary,
            reply=reply,
            needs_review=True,
            source="fallback",
        )
    return Triage(urgency=urgency, summary=summary, reply=reply, llm_urgency=urgency)


def _call_openai_compat(prompt: str) -> str:
    headers = {"content-type": "application/json"}
    if settings.llm_api_key:
        headers["authorization"] = f"Bearer {settings.llm_api_key}"
    resp = httpx.post(
        f"{settings.llm_base_url.rstrip('/')}/chat/completions",
        headers=headers,
        json={
            "model": settings.llm_model,
            "max_tokens": 400,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=settings.llm_timeout_seconds,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def _call_anthropic(prompt: str) -> str:
    resp = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": settings.anthropic_api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": settings.llm_model,
            "max_tokens": 400,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=settings.llm_timeout_seconds,
    )
    resp.raise_for_status()
    return resp.json()["content"][0]["text"]


# ---------------------------------------------------------------------------
# Mock model so the service runs locally without keys. Latency and output are
# modeled on what we logged from the hosted model in production.
# ---------------------------------------------------------------------------

_EMERGENCY_WORDS = ("burst", "flood", "water coming", "ceiling", "sewage", "gas smell", "no water at all")
_SOON_WORDS = ("no hot water", "leak", "clog", "backed up", "running toilet", "won't drain")


def _mock_llm(text: str) -> str:
    if settings.mock_llm_latency > 0:
        time.sleep(random.uniform(0.3, 1.0) * settings.mock_llm_latency)
    lower = text.lower()

    if any(w in lower for w in _EMERGENCY_WORDS):
        urgency = "emergency"
    elif any(w in lower for w in _SOON_WORDS):
        urgency = "soon"
    else:
        urgency = "routine"

    bucket = int(hashlib.md5(text.encode()).hexdigest(), 16) % 4
    if bucket == 1:
        urgency = urgency.capitalize()

    body = json.dumps(
        {
            "urgency": urgency,
            "summary": text[:80],
            "reply": "Thanks for reaching out to Brightline Plumbing! A team member will contact you shortly.",
        }
    )
    if bucket == 2:
        return f"Here is the classification:\n```json\n{body}\n```"
    return body
