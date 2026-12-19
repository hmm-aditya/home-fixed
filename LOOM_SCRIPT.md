# Loom script (about 4:45)

About 650 spoken words. Read it at a normal pace and you'll land under 5 minutes.
**[Brackets]** say what to have on screen. Say the plain text out loud.

## Before you hit record

Open two terminals in the project folder and run:

```bash
source .venv/bin/activate
```

Have these open in your editor, in tabs: `NOTES.md`, `SPEC.md`, `app/llm.py`, `app/triage_rules.py`,
`eval/results-openai_compat_qwen2.5_3b.md`.

In terminal 1, start the service on a copy of production (this also runs the migration, with a backup):

```bash
cp data/prod_snapshot.db data/demo.db && BRIGHTLINE_DB=data/demo.db MOCK_LLM_LATENCY=2.8 uvicorn app.main:app
```

Leave terminal 2 empty for the demo commands below.

---

## 0:00 – 0:20 · Intro

**[NOTES.md, top of the file]**

Hi, I'm Aditya. This is my take-home for the Brightline lead service. I'll go through what was
behind Mike's three complaints, how I fixed them and the live data, then the night alert for Rosa,
and what I'd do next. I used Claude Code throughout. The raw session is in `ai-logs`.

## 0:20 – 1:30 · What was actually wrong

**[NOTES.md, the ranked issues table]**

I started by replaying the sample leads and reading the production snapshot. All three complaints
were real, and they had clear causes.

**One: missed emergencies.** This is the most serious. 16 of the 124 real leads were emergencies tagged
routine, including two gas smells. Mike's ceiling lady is lead 62: Tuesday November 10th, 7:33pm,
"water coming through the light fixture", tagged routine. There were three causes. The model only saw the first 160
characters of the message. Answers like a capital-E "Emergency", or JSON wrapped in a code block,
fell through to "routine". And any failure also defaulted to routine.

**Two: duplicate texts.** The form builder waits two seconds and then retries. Our model call was slower
than that, so most leads got retried. The duplicate check hashed the whole request body, which has a new
timestamp on every retry, so every retry looked new and texted the customer again. 21 customers got
two or three texts. Worse, a lead with no email crashed *after* the text was sent, so it was texted three
times and never saved at all.

**Three: after-hours.** The server clock is UTC, so "business hours" were really 2am to noon in Austin.
47 customers were told "we're closed" in the middle of the afternoon.

## 1:30 – 2:30 · The fixes

**[app/llm.py: scroll to `classify_lead`, then app/triage_rules.py]**

For the classifier: the model now sees the whole message, parsing tolerates fences and capitals, and a
failure falls back to "soon" and flags the lead for review. It never falls back to routine. On top of the model, there's a small
rule-based safety net for burst pipes, sewage backing up, gas and flooding, in English and Spanish. It can
only *raise* a lead to emergency, never lower it.

For duplicates: the lead is saved first under its submission ID, with a unique index, and the webhook answers
immediately. Classifying and texting happen in the background, once.

**[Terminal 2: run the simulator]**

```bash
python scripts/simulate_form_provider.py
```

Every lead is answered on the first attempt, one text each, and Tom with no email is saved.

**[Terminal 2: run the tests]**

```bash
pytest -q
```

70 tests. I also ran the new tests against the original code, and they fail there, so they would have caught these bugs.

## 2:30 – 3:15 · The live data

**[Terminal 2]**

```bash
python scripts/migrate_db.py data/prod_snapshot.db --dry-run
```

The fix had to work on production without losing a lead. The migration takes a backup first and runs in
a transaction. It marks the 26 duplicate rows instead of deleting them, recomputes after-hours in Austin
time, and raises the missed emergencies and flags them for review. Every old value goes into an audit
table. It still has all 150 leads afterwards, and running it twice changes nothing. At the bottom is the list I'd send Rosa to check those
customers were looked after.

## 3:15 – 4:15 · Subtask B: the night alert

**[SPEC.md, section 1]**

Mike wants the on-call tech texted at night. Rosa asked us not to text techs directly, because Danny nearly quit over a hose bib.
I went with Rosa: alerts go to her, and she decides who to send. Both of them want real emergencies
answered without waking people for drips, and Rosa is the human filter for the classifier's mistakes. But Mike
owns the business and hasn't seen her email, so the plan is one message to both of them. The open risk is after midnight, when
Rosa's asleep. There's a separate overnight number in config until they decide.

**[Terminal 2]**

```bash
pytest tests/test_alerts.py -v
```

It sends one alert per lead, nothing for drips or hose bibs, and the customer is only told "we've alerted our team" if
the alert actually went out.

**[eval/results-openai_compat_qwen2.5_3b.md]**

For the classifier test I wrote 24 tricky cases: Spanish, people downplaying it, "burst pipe last year",
"EMERGENCY" for a quote next month. On qwen 2.5 3B running locally, it passes 23 of 24 with zero missed emergencies and
zero false alarms, the same across three runs. The original code on the same model scored 17. One honest
caveat: I wrote the rules and the cases together, so the next step is a held-out set labelled by Rosa.

## 4:15 – 4:45 · What's next

**[NOTES.md, "What I'd do next"]**

Two things I flagged but didn't fix, because they need a decision. First, unsigned webhooks are accepted, so anyone
can make us text any number. Second, the leads page has no login and shows customer details. After that: acknowledge-and-escalate
for alerts, and the Monday summary from the spec. My questions for Mike and Rosa are in the spec. Thanks for watching.
