"""Deterministic emergency safety net.

The LLM decides urgency, but a small model can miss obvious emergencies, and a
missed emergency costs far more than a false alarm (water through a ceiling
overnight vs. one extra phone call). These rules can only *raise* a lead to
emergency, never lower it. They look for active, ongoing damage or a safety
hazard, in English and Spanish (a real share of Austin customers write in
Spanish).

Keep the patterns specific: they also drive the after-hours on-call alert, so a
pattern that matches "drippy faucet" would wake somebody up.
"""

import re
from typing import Optional

_EMERGENCY_PATTERNS = [
    # Burst / broken pipes and uncontrolled water
    r"\b(pipe|line|hose)s?\b[^.!?]{0,30}\b(burst|bursted|busted|broke|broken|split|cracked)\b",
    r"\bburst(ing)?\b",
    r"\bflood(ed|ing)?\b",
    r"\bwater\b[^.!?]{0,40}\b(coming|pouring|gushing|spraying|dripping|leaking|running)\b[^.!?]{0,25}\b(ceiling|light fixture|light|wall|floor|everywhere)\b",
    r"\b(ceiling)\b[^.!?]{0,40}\b(leak|leaking|dripping|water|collaps|sagging)",
    r"\b(pouring|gushing|spraying)\b",
    r"\bwon'?t stop\b",
    r"\bcan'?t (turn|shut) (it |the water )?off\b",
    r"\b(standing|inches of) water\b",
    # Sewage coming back into the house
    r"\bsewage\b[^.!?]{0,40}\b(back(ing|ed)? up|coming up|overflow|everywhere|floor|tub|shower)",
    r"\b(back(ing|ed)? up|overflow\w*)\b[^.!?]{0,40}\bsewage\b",
    r"\b(sewer|main( sewer)? line|main drain)\b[^.!?]{0,30}\b(back(ing|ed)? up|clogged|blocked)\b",
    r"\bsmells? like sewage\b[^.!?]*\bback(ed|ing)? up\b|\bback(ed|ing)? up\b[^.!?]*\bsmells? like sewage\b",
    r"\b(toilet|tub|shower)\b[^.!?]{0,30}\boverflow(ing|ed|s)?\b",
    # Gas / carbon monoxide
    r"\b(smell(s|ing)? (of |like )?gas|gas (smell|leak|odor)|rotten eggs?)\b",
    r"\bcarbon monoxide\b|\bco detector\b",
    # Losing the whole supply / flooding risk
    r"\bno water at all\b|\bno water (in|anywhere in) the (whole )?house\b",
    r"\bsump pump\b[^.!?]{0,60}\b(not|isn'?t|won'?t|stopped|failed|dead)\b",
    # Spanish
    r"\brevent(ó|o|ada|ado)\b",
    r"\binund(ad|ación|acion|ando)",
    r"\bagua por todas partes\b",
    r"\baguas negras\b",
    r"\bolor a gas\b|\bfuga de gas\b",
]

_COMPILED = [re.compile(p, re.IGNORECASE) for p in _EMERGENCY_PATTERNS]

# Phrases that describe something in the past or a hypothetical, e.g.
# "we had a burst pipe last year, now we want a quote to repipe".
_PAST_CONTEXT = re.compile(
    r"\b(last (year|month|winter|summer)|years? ago|months? ago|in the past|previous(ly)?|"
    r"after the (freeze|flood)|already (fixed|repaired)|was fixed|got fixed|insurance claim)\b",
    re.IGNORECASE,
)

_GAS = re.compile(r"\b(gas|rotten eggs?|carbon monoxide|olor a gas|fuga de gas)\b", re.IGNORECASE)


def emergency_signal(message: str) -> Optional[str]:
    """Return the matched phrase if the message describes an active emergency."""
    text = message or ""
    for pattern in _COMPILED:
        match = pattern.search(text)
        if match:
            # A gas smell is always urgent, even if they also mention the past.
            if _PAST_CONTEXT.search(text) and not _GAS.search(match.group(0)):
                continue
            return match.group(0)
    return None


def mentions_gas(message: str) -> bool:
    return bool(_GAS.search(message or ""))
