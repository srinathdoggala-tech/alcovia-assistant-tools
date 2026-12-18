# Alcovia assistant tool layer

Eight tools behind `POST /tools/<name>`, plus `GET /tools` and `POST /reset`. Python 3.10+, FastAPI, in-memory data loaded from `data/`.

```
pip install -r requirements.txt
python -m app            # http://localhost:8000   (PORT=... to change)
python -m pytest -q      # the full suite, ~8 s, includes a run against a real server process
```

## How it is built

- `app/store.py`: loads the JSON and **cleans it once** (everything under "What I found"). Tools never see raw data.
- `app/access.py`: **every permission rule**. Identity is `(caller_id, role)` checked against the students/parents/coaches tables; the students a caller may act for come from `students.json` only. `require_student` and `require_session` are the only doors to student data.
- `app/policy.py`: **every reschedule rule**. `app/schema.py`: the same JSON schemas served by `GET /tools` are the ones enforced.
- `app/tools/`: one small function per tool. `registry.py` is the single dispatch path (identity → validation → handler under a lock → envelope; a crash becomes an error envelope, never a 500).

## What I found in the data, and what I did

| Finding | Decision |
|---|---|
| `internal_note` holds a **prompt injection** (S010) and private family details (S012) | Never returned, to anyone, including coaches. Only `summary_for_family` is exposed (as `summary`). |
| S057 duplicated; S007/S008 in UTC; S006 "scheduled" but 15 Dec and already held; S009 cancelled | Deduped; all times shown in IST; S006 treated as past/completed; cancelled is neither upcoming nor past (only in the unfiltered list). |
| Progress log: `st003`, three `DD/MM/YYYY` dates, unsorted | Normalised to `ST003` and ISO dates (day-first: `07/12` read as month-first would be July, outside every other date), sorted. |
| L057 says ST002's prototype is "still pending"; the roadmap (last edited 1 Dec) says done | Status is not rewritten. Any milestone a newer log mentions gets a neutral `note` quoting the log and the roadmap's date; the tool does not judge whether they agree. |
| ST015 (joined 14 Dec) has no roadmap; ST013 is paused; ST011's name is `" aarav khanna"` | `not_found` "no roadmap yet" (not an empty roadmap); paused families can still escalate/give feedback but cannot reschedule; name cleaned. |
| FAQs contradict: F002 vs F017 (reschedule), F003 vs F018 (refund); F020/F021 are internal | Newest `updated_at` wins and the stale one is dropped; internal FAQs are for coaches only. |
| F016: no sessions 30 Dec – 3 Jan, yet S068 (3 Jan) is in that window | Auto-cancelled at load (`status="cancelled"`); no *new* reschedule may land in the break. |

## Decisions and assumptions (please read)

- **Errors.** Not your student → `forbidden`; no such id → `not_found`; bad or missing argument, or a policy refusal → `invalid_request` (the message says why); `needs_clarification` when a caller who acts for several students omits `student_id`, or `new_datetime` has no timezone. A caller with exactly one student who omits `student_id` also gets `invalid_request`: I never guess a student, even when there is only one, so a family that later gains a second student can't have a call silently land on the wrong one. Known trade-off: a made-up id is `not_found` and another family's id is `forbidden`, so a caller could probe which ids exist. I kept it because each answer is what was asked and ids are sequential and carry no data; nothing about a student is ever returned. An unexpected server fault also comes back as `invalid_request` (only four codes exist), but its message says it is our fault and not to retry. Tool results are HTTP 200 with the envelope; an unknown tool is 404.
- **Reschedule** (F017: 12 h notice, 3 a month): session must be upcoming and scheduled; ≥12 h before its current start; new time ≥12 h from now; not in the winter break; no clash with the same student or mentor; ≤3 *distinct* sessions per student per **calendar month** (counted by the new session's month — F017 doesn't specify which month; this prevents gaming by moving sessions across months); paused students refused. Teens, parents and the assigned coach may all reschedule; refused calls change nothing and are not logged.
- **FAQ search** is keyword scoring with a small synonym list, and needs most of the query's words to match. It returns nothing rather than a near miss (e.g. "retention discount" does not return the sibling discount).
- **Escalate** always goes to the student's assigned coach (never chosen by the caller); `reason` is a free snake_case label, normalised. Identical repeated calls are not de-duplicated.
- `actions_log.jsonl` is truncated on startup and on `/reset`. Unknown arguments are rejected so the model learns from the error.

## Tests (`tests/`)

Written against the data, not the code: the full caller × student × tool permission matrix (derived from the raw files), a leak scan of every response, one test per planted data problem and per reschedule rule, state-unchanged-after-refusal checks, a hostile-input fuzz, a concurrency race, and an end-to-end replay of `sample_calls.json` against a running server. **373 tests pass.**

## Architecture Decisions (ADR)

- **ADR-001**: In-memory store with `threading.RLock` — sufficient for single-process demo; swap to Redis + Lua scripts for production atomicity.
- **ADR-002**: Fixed clock from `meta.json` — eliminates flakiness; all time logic testable.
- **ADR-003**: Single `check_reschedule` function — all scheduling rules in one place, auditable, no drift between validation and enforcement.
- **ADR-004**: `internal_note` never exposed — defense-in-depth against prompt injection; only `summary_for_family` is user-facing.
- **ADR-005**: Monthly limit by *new session's calendar month* — most faithful to "3 sessions a month" (F017); prevents gaming by moving sessions across months.

## Not done / uncertain

No auth beyond the supplied identity (as specified). Error-code choice for policy refusals (`invalid_request` for business rules) is a judgement call. `GET /tools` serves the schema as both `input_schema` and `parameters` because the brief does not name the field.
