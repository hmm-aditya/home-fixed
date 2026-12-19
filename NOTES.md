# NOTES

## For Mike

Three things were broken.

**Duplicate texts.** Your form builder waits 2 seconds for a reply. The AI step took longer, so it re-sent each lead, and each re-send texted the customer again. 21 customers got 2–3 texts. Now every lead is saved first, we answer straight away, and each lead gets exactly one text. Leads with a blank email used to be lost; fixed too.

**The ceiling lady.** Tuesday Nov 10, 7:33pm (lead #62). The AI only read the first 160 characters, and some of its answers were misread as "routine". Now it reads everything, and a backup check catches burst pipes, sewage, gas and flooding every time. 16 past emergencies were mislabelled; they're flagged for review.

**After-hours.** It used the server's clock, which runs 6 hours ahead of Austin, so 47 customers were told "office closed" in the afternoon. Fixed. At night, emergencies now text Rosa.

## For our team

### Issues, ranked by impact on Mike's business

| # | Issue | Cause | Status |
|---|---|---|---|
| 1 | Emergencies tagged routine (16 of 124 unique leads, incl. 2 gas smells) | Message cut to 160 chars before the model; `"Emergency"` (capitalized) and ```json-fenced answers fell through to `routine`; any failure defaulted to `routine`; vague prompt | **Fixed** |
| 2 | Duplicate texts + lost leads | Idempotency key = hash of raw body, which changes per retry (`delivered_at`); processing (up to 2.8s) slower than the 2s retry timeout; SMS sent before insert; missing email → NOT NULL → 500 after texting → retried 3×, lead never saved | **Fixed** |
| 3 | After-hours wrong | `datetime.now()` on a UTC server compared to 8–18 → "business hours" were 2am–noon Austin. 47 customers told "closed" during business hours, 5 told "reach out shortly" at night. Reply always said "tomorrow" (wrong Fri/Sat). Emergencies after hours: nobody alerted | **Fixed** (needed for Subtask B) |
| 4 | Unsigned webhooks accepted | `verify_signature` returns True when the header is missing, so anyone can create leads and make us text any number (SMS pumping, Twilio bill, spam to strangers). Also a real-looking secret hard-coded as the default in `config.py` | Flagged. Needs answer: are dashboard tests still needed? Rotate the secret |
| 5 | `/leads` has no auth | Customer names, phones, addresses readable by anyone who can reach port 8000 | Flagged. Put behind basic auth / VPN |
| 6 | Repo ≠ production | `sms.py` raises `NotImplementedError` for Twilio: "configured on the production server only". Prod runs code we can't see or test | Flagged. Get the prod code into the repo |
| 7 | Model writes customer texts unreviewed | Could promise times/prices | Mitigated: prompt forbids it, length capped. Templates would be safer |
| 8 | Phone formats not normalized | `(512) 555-0190` passed to SMS as-is | **Fixed** (E.164) |
| 9 | No monitoring | Failures were only in logs | Partly: `status`, `needs_review`, `error`, `reply_status` columns now on each lead |
| 10 | Small things | Timestamps shown in UTC on `/leads`; non-constant-time HMAC compare (**fixed**); DB connections never closed (**fixed**); blocking sync work in async handler (**fixed**: runs in background); no holiday calendar; `processed_events` now unused | Listed |

### What I did to the live data

`scripts/migrate_db.py` (dry-run mode available) and automatic at startup:
1. Online backup (`<db>.pre-v2-<timestamp>.bak`) before any change.
2. Each migration in one transaction; failure rolls back (tested).
3. **Duplicates:** 26 rows marked `duplicate_of` → original. Not deleted. Same `submission_id`, or for the 45 older rows without one, same phone + message within 120s. Hidden from `/leads` (`?include_duplicates=true` shows them).
4. **after_hours** recomputed in America/Chicago for 64 rows.
5. **Urgency:** 16 unique leads raised to emergency by the safety net, flagged `needs_review`. Never lowered anything. The follow-up list prints at the end of the script; Rosa should confirm those customers were looked after (2 gas smells: #9, #150).
6. Every old value is in `lead_changes`, so any change can be reversed.
7. Verified: 150 leads before and after, messages unchanged; second run is a no-op.

I did not modify `data/prod_snapshot.db` itself. Run: `cp data/prod_snapshot.db data/working.db && python scripts/migrate_db.py data/working.db`.

### Subtask B

See `SPEC.md`. Built: night emergency alert to Rosa (`ALERT_DISPATCHER_PHONE`, optional `ALERT_OVERNIGHT_PHONE` for midnight–8am), once per lead, with honest customer reply. 15 tests in `tests/test_alerts.py`.

**Classifier test** (`eval/`, `scripts/eval_classifier.py`): 24 cases, 9 emergency / 6 soon / 9 routine, most chosen to be tricky (Spanish, downplayed, past-tense "burst pipe", "EMERGENCY!!!" for a quote, "gas line" install, Danny's hose bib).

| Model | Pipeline | Model alone | Missed emergencies | False emergencies |
|---|---|---|---|---|
| `qwen2.5:3b` via local Ollama, temp 0, 3 runs | **23/24** (stable) | 22/24 | 0 | 0 |
| Original code + prompt, same model | 17/24 | – | 1 | 4 |
| Mock | 18/24 | 14/24 | 0 | 3 |

The one failure: "No hot water since this morning" → routine (expected soon). I used `qwen2.5:3b` because it was already installed; `llama3.2` was not. **Caveat:** the rules and the cases were written together, so the safety-net number is optimistic.

### What I'd do next

1. Hold-out eval on real leads labelled by Rosa; track missed-emergency rate weekly.
2. Require webhook signatures; rotate the secret; auth on `/leads`.
3. Alert acknowledgement + escalation (inbound SMS), on-call rotation.
4. Monday summary per `SPEC.md` (add `job_type` to the classifier first).
5. Reprocess leads stuck in `received` after a crash; alert on `needs_review`.
6. Show local time on `/leads`; holiday calendar.

### Assumptions / questions

Questions for Mike and Rosa are in `SPEC.md` §4. I didn't email AgileMorph; assumptions are listed there.
