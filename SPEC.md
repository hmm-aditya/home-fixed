# SPEC: Night emergency alert + Monday lead summary

## 1. Rosa's email: what we do and why

**Decision: night emergency alerts go to Rosa (the dispatcher), not straight to a tech. Mike gets told, and switching to direct-to-tech is a config change, not a code change.**

- Mike and Rosa want the same thing: real emergencies answered fast, and nobody woken up for a drippy faucet. They differ only on who gets the first text.
- The classifier will sometimes be wrong. With Rosa in front, a false alarm costs Rosa one look at a text she offered to read. Sent straight to a tech, it costs a woken tech, and Danny nearly quit over exactly that.
- Rosa runs dispatch and knows who's on call. Mike's own goal ("whoever's on call gets a text right away") is still met, with one human check.
- Mike owns the business and hasn't seen Rosa's email, so we don't overrule him quietly. We send **one message to both of them** saying what we built, why, and the one decision they need to make together: who covers after midnight.
- **The gap in Rosa's plan:** she's up until about midnight. If a pipe bursts at 2am and her phone is on silent, we're back to Mike's original complaint. Until they decide, alerts between midnight and 8am go to a separate overnight number if one is configured (`ALERT_OVERNIGHT_PHONE`), and otherwise still go to Rosa. We'll flag this in the message as the open risk.

## 2. Night emergency alert (built)

**Trigger:** a new lead whose final urgency is `emergency`, submitted outside business hours (Mon–Fri 8am–6pm Austin time; evenings, nights and weekends count as "night").
- **Urgency:** the model's answer, plus the safety net in `app/triage_rules.py`. The net can only raise a lead to emergency: burst pipe, water through a ceiling or wall, water that won't stop, flooding, sewage backing up, gas smell, sump pump failing, no water at all, in English and Spanish. It never matches "drip", "running toilet" or "leaky hose bib".
- **Who gets it:** `ALERT_DISPATCHER_PHONE` (Rosa). From midnight to 8am it goes to `ALERT_OVERNIGHT_PHONE` if that's set.
- **Once per lead:** a unique row in the `alerts` table, so retries and restarts never send a second alert.
- **Alert text:** `URGENT Brightline lead #151 (Tue 9:42 PM): Linda Morales, 2214 Elm St. "water coming through the ceiling…" Call: +15125550142`. Plain text, no emoji (an emoji halves how much fits in one SMS).
- **Customer text:** "We've alerted our on-call team and someone will call you as soon as possible", plus one safety line: shut off the main water valve, or leave the house and call 911 if it's gas. If no alert could be sent, the customer gets the normal after-hours text, so we never promise a call nobody will make.
- **Failures:** a failed alert is logged and recorded as `failed`, and the lead is flagged `needs_review`. Rosa sees it on the leads page in the morning.
- **Not built (next):** reply "OK" to acknowledge, with escalation to the next person if nobody answers in 15 minutes. That needs inbound SMS. Also an on-call rotation calendar.

## 3. Monday summary email (spec only)

- **When:** every Monday at 7am Austin time, covering the previous Monday 00:00 to Sunday 23:59.
- **To:** Mike (and Rosa, if Mike agrees).
- **Contents:**
  - unique leads (duplicates excluded) and the change from last week
  - counts by urgency, and by business hours vs after hours
  - counts by **job type** (water heater, leak, drain/sewer, toilet, fixture, gas, install/remodel/quote, other); this needs one new field from the classifier
  - number of night alerts, who got them, and how many failed
  - leads still flagged `needs_review`
  - top 5 emergencies with name and time
- **Build:** a `scripts/weekly_summary.py` run by cron, so it doesn't depend on the web process. It sends through a transactional email provider with an SPF/DKIM-verified sender. It sends the summary once per week even if run twice (a `summaries_sent` table) and sends a short "no leads" email rather than nothing.

## 4. Questions for Mike and Rosa

1. Who covers 12am–8am, and do you both agree to Rosa-first? (This is the decision that blocks everything else.)
2. Rosa's mobile number, and the on-call tech's numbers and rotation.
3. Is "night" all after-hours time including weekends, or only, say, 9pm–7am? What about holidays?
4. Should emergencies during business hours also text the office, or is the leads page enough?
5. Can we promise customers a call-back time (e.g. "within 30 minutes")? Is there a 24/7 number to put in the text?
6. Does Brightline handle gas at all, or should gas leads only get "leave and call 911 / the gas company"?
7. If Rosa doesn't reply within 15 minutes, should we escalate? To whom?
8. Summary: which email address(es)? Does "what kind" mean urgency or type of job? Any figure you already track by hand?

## 5. Assumptions until we hear back

- **Night:** any time outside Mon–Fri 8am–6pm Austin time. No holidays.
- **Who gets alerts:** Rosa at all hours, unless an overnight number is configured.
- **What triggers an alert:** emergencies only, never "soon".
- **Customer text:** no specific call-back time is promised.
- **Job type:** for the summary we'll categorize by job type, and also show urgency.
