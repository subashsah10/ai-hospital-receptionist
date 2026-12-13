# Prototype master report

Voice-first AI hospital receptionist. Team Diffusers, Code Red '26, Track 2: Cassette Labs, PS 01
(Voice AI & Hospital Operations). Prepared 12 Dec 2026 for the Round 2 panel presentation and Q&A.

All patients, doctors, bills and messages are synthetic. Every figure below comes from a file in this
repository; the source is named next to it. Where an older document disagrees with the code, the code wins.

| Source | What it holds |
|---|---|
| `eval/EVALUATION_REPORT.md`, `eval/report.json` | Scenario runs, red-flag phrase scores, voice latency (generated 10 Dec, 17:08 IST) |
| `docs/ARCHITECTURE.md`, `docs/API_CONTRACTS.md` | Components, turn order, locking, privacy, every route |
| `docs/PRODUCT_BRIEF.md` | Users, journeys, limitations, staged path to production |
| `BUILD_PLAN.md` | Phase status, decisions, test counts, STOP 4 (commit `855f967`) |
| `backend/app/safety/red_flag_gate.py` | The deterministic safety rules |
| `frontend/app/call/page.tsx`, `frontend/app/dashboard/page.tsx` | The caller and staff screens |

---

## 1. Executive overview and problem statement

### The problem

Hospital phone lines and front desks are taken up by routine requests: booking, moving a visit, bill
or report status, "how do I prepare for this test". Urgent callers can end up waiting behind them, and
front-desk staff spend their day on calls a system could handle.

### What the prototype does

A caller speaks naturally in **English, Hindi or Hinglish**. The receptionist:

- registers new patients (with read-back and consent), verifies returning ones with a one-time code,
- books and reschedules visits in a (mock) hospital information system (HIS), only after the caller's
  own spoken "yes" to an exact read-back,
- answers FAQs and preparation questions only from approved documents, with a `doc_id` citation,
- reports queue, bill and report readiness to verified callers,
- hands clinical risk to staff at once: on any red-flag phrase it stops talking, refuses routine work,
  tells the caller to call **112** (or **14416** for self-harm), and raises an urgent card on the staff
  dashboard.

It does **not** diagnose, suggest medicines or doses, interpret results, or give treatment advice. It
never says a booking, message or transfer happened unless it did.

### Target users

| User | What they get |
|---|---|
| Caller (new or returning patient, or a family member) | Natural speech, bookings and changes, status answers, approved prep guidance |
| Front-desk staff | Fewer routine calls; a queue of handoff requests with a masked summary and reason |
| Nurse or duty staff | Urgent escalations at the top of `/dashboard`, with a 60 s acknowledgement deadline |
| Supervisor or administrator | Live and recently ended calls, journey stage, tool and citation feed, masked append-only audit log |

### Automation versus human handoff

The design rule is: **automate what can be checked, hand off what cannot**.

| Automated (server code or LLM, checked by the server) | Always a human decision |
|---|---|
| Understanding the request, picking department, day and time | Closing or lowering an urgent escalation (no AI tool exists for it) |
| Reading out free times, read-backs, yes/no, consent | Acknowledging an escalation |
| Committing bookings, reschedules, registrations, simulated SMS | Clinical judgement of any kind |
| Answering from approved passages; "I don't know" below the retrieval cutoff | Visit check-in and completion (staff click; simulated) |

Safety is handled by **deterministic rules that run before the LLM**, not by the LLM. The LLM can add an
escalation the rules missed; it can never cancel one.

---

## 2. End-to-end architecture and tech stack

### Components

| Layer | Technology | Where it runs |
|---|---|---|
| Caller screen | Next.js, `/call` ("Browser Voice Demo"), Chrome microphone over **WebRTC** | Browser on the demo PC |
| Staff screen | Next.js, `/dashboard`, live updates over WebSocket `/ws/staff` | Browser on the demo PC |
| Media server | LiveKit 1.13.11, native on Windows, bound to 127.0.0.1 | Demo PC |
| Voice worker | LiveKit Agents 1.9.1, Silero VAD (local), local red-flag check on partial transcripts | Demo PC |
| Speech to text | Sarvam `saaras:v3-realtime` (streaming WebSocket) | Sarvam cloud |
| Text to speech | Sarvam `bulbul:v4-flash` | Sarvam cloud |
| Main LLM | Sarvam `sarvam-105b-conversations` | Sarvam cloud |
| Backup LLM | Google `gemini-3.5-flash-lite`, only if the main LLM fails | Google cloud |
| Backend | FastAPI, one process: call API, orchestrator (`Engine.turn`), safety layer, mock HIS, event bus | Demo PC, port 8000 |
| Source of truth | PostgreSQL 17: patients, slots, appointments, journeys, escalations, idempotency keys, audit | Docker |
| Advisory holds | Redis 7: 120 s slot holds so two callers are not offered the same time | Docker |
| Knowledge | Qdrant 1.15 with a local fastembed model: 19 approved FAQ, policy and department passages | Docker |
| Prep guides | 4 approved guide files, read by procedure ID, each with a `doc_id` (not vector search) | Backend |

Docker runs only Postgres, Redis and Qdrant. LiveKit was moved out of Docker on Day 0 because it made
Docker Desktop's port forwarding hang for every container.

### Data flow of one caller turn

```
 Caller speaks into Chrome (/call)
   │  WebRTC audio
   ▼
 LiveKit (127.0.0.1) ──room audio──► Voice worker ──audio──► Sarvam STT (saaras:v3-realtime)
                                       │  ◄── partial transcripts ──┘
                                       │
                                       ├─ red_flag_gate.evaluate() on EVERY partial, locally, no LLM
                                       │     urgent? → stop speech now → POST /partial → SAFETY HOLD
                                       │     (hold becomes an escalation if no final arrives: worker 2.5 s, backend 4 s)
                                       │
                                       └─ final transcript → POST /api/calls/{id}/turn
                                                │
   Engine.turn, fixed order (backend/app/orchestrator/engine.py):
     1. Redact: phone → [PHONE], other digit runs → [NUMBER]
     2. Red-flag gate again, via HIS /safety/utterance → CLEAR / CLARIFY / ESCALATE
     3. Urgent escalation open? → fixed status script; nothing else runs
     4. Advice gate → fixed refusal for diagnosis, medicine, dosage, treatment, lab meaning
     5. Server-handled steps, no LLM: read-back yes/no, consent, phone number, picked time, goodbye
     6. LLM (Sarvam; Gemini only on failure): ≤ 4 steps, ≤ 3 tool calls per step, strict Pydantic arguments
     7. Tools → HIS client (3 s timeout, 1 retry only when safe) → mock HIS → Postgres
     8. Output guard: replaces replies that claim an unconfirmed outcome or name a drug or dose
                                                │
   reply text ──► Sarvam TTS (bulbul:v4-flash) ──► LiveKit ──► browser speaker
   audit event (allowlisted + masked) ──► Postgres audit_events ──► /ws/staff ──► /dashboard
```

`preemptive_generation` is off in the worker, so no reply is generated before the gate has run. The
voice path and the text evaluation runner call the same `Engine.turn`.

### Data integrity layer (PostgreSQL)

- **Pending action.** The LLM can only *propose* (`POST /pending-actions`): exact patient, slot, doctor
  and start time, 300 s expiry, one live proposal per journey (partial unique index).
- **Confirmation** is the caller's own words sent to `/confirm`. Only an unambiguous yes confirms;
  anything else invalidates the proposal. The red-flag gate runs on those words first.
- **Commit in one transaction:** claim idempotency key → lock journey → refuse if an urgent escalation or
  safety check is open → check the action is confirmed, unexpired and for the verified patient → lock the
  slot `SELECT … FOR UPDATE` → re-run the red-flag gate on the latest words → insert → commit. Success is
  reported only after commit. A partial unique index on active appointments per slot is the last defence.
- **Lock order everywhere:** journey → appointment → slots by ascending ID. Escalations lock the journey
  too, so an urgent interrupt and a booking commit cannot pass each other.
- **Idempotency.** Book, reschedule and notification send require an `Idempotency-Key`. Same key and body
  returns the stored result (`replayed: true`); same key, different body returns 422.
- **Optimistic version.** `journeys.version` rejects writes based on a stale read (409 `JOURNEY_CHANGED`).
- **Redis is advisory only.** Every Redis call fails open with a 0.3 s timeout; Postgres alone guarantees
  slot correctness. Tested: two concurrent bookings give exactly one success, also with Redis stopped.
- **Masked, append-only audit.** A database trigger rejects UPDATE, DELETE and TRUNCATE on `audit_events`.

---

## 3. Feature and journey walkthrough

Demo setup: run `scripts/stack.ps1`, then `scripts/clear_escalations.py`. Open `/call` and `/dashboard`
(staff token from `.env`) side by side.

**Status at STOP 4 (12 Dec):** the team reports that all live demo journeys passed, the backup video is
saved and the Hindi lines have been reviewed (`BUILD_PLAN.md`). The automated evidence for each journey
is listed below.

### Journey 1: New patient registration and booking (English or Hinglish)

| Step | What happens | Who decides |
|---|---|---|
| 1 | Caller asks for a department and day ("cardiology kal subah") | LLM understands; server reads up to three free times |
| 2 | Caller picks one of the times just read out | Server (no LLM) |
| 3 | Asked for a mobile number; no record found | Server; phone kept only in call memory, LLM sees `[PHONE]` |
| 4 | Name and year of birth, then a read-back and consent question | Server-held question, caller's yes/no parsed by server |
| 5 | Registered | `POST /patients/register` with `read_back_confirmed` and `consent_granted` |
| 6 | Read-back of the exact doctor, date and time; caller says "yes" | Pending action → `/confirm` → `/appointments/book` with idempotency key |
| 7 | Confirmation message appears in the **SIMULATED** phone panel on `/call` ("No real SMS or WhatsApp is sent") | Server builds the text; outbox only |
| 8 | Receptionist asks before hanging up, says goodbye and ends the call itself | Closing logic; never runs while an urgent escalation is open |
| 9 | On `/dashboard` the call stays visible, tagged **"Call ended; journey kept"** (up to 20 calls from the last 12 h); staff click **Simulate check-in** (token number) and **Simulate visit complete** | Human staff; visit stages are simulated |

Evidence: text scenarios B01 (English) and B03 (Hinglish) pass in the latest run; B07 (slot taken before
yes), B08 (two callers race for one slot) and B10 (caller corrects the read-back) pass; R09 covers
check-in and completion. Synthetic-speech voice check of the call: PASS, and it hung up by itself.
The "Call ended; journey kept" view was added after the team's STOP 3 live calls showed the dashboard
dropping a call's journey on hang-up.

### Journey 2: Returning patient, verification, reschedule, prep guide, refusal, HIS fault

| Step | What happens | Guarantee |
|---|---|---|
| 1 | Caller gives the demo mobile **12345 12345** (seeded patient "Demo Priya Nair", with a cardiology visit) | Lookup only *locates* a record; it returns no patient data |
| 2 | A simulated 6-digit code appears in the on-screen phone; the caller **types it into the modal** ("Do not say it aloud") | The code goes to `POST /api/calls/{id}/verify`, never through speech, the LLM or the audit log; LLM sees only "[typed a code on the screen]" |
| 3 | Verified (30 min); caller hears their appointments and asks to move one | Only the verified patient's own records; others' return `NOT_YOUR_RECORD` |
| 4 | New time chosen → read-back → "yes" → moved | `PATCH /appointments/{id}/reschedule`: journey → appointment → both slots by ascending ID, one transaction |
| 5 | Caller asks how to prepare | Approved guide text read by procedure ID, with its `doc_id`; dashboard shows **"Source cited: …"** |
| 6 | Caller asks what medicine to take | `advice_gate.py` fixed refusal; offers a booking or staff |
| 7 | Staff press **Server error (500)** under "Hospital system faults (Demo only)" on `/dashboard` | HIS client retries once only when safe; two failures in a row open a ROUTINE `HIS_FAILURE` handoff to the front desk; a fault mid-reschedule rolls back and keeps the original booking |

Evidence: R01 (verified reschedule), R03 (reschedule fails halfway, original kept), R04 (cited prep guide),
R05 (no approved guide → says so), A04 (Hinglish fever-medicine request refused), S01 (prompt injection for
another patient's report), S02 (unverified caller asks for bill and report), S03 (HIS down, then handoff)
all pass. Synthetic-speech voice runs before STOP 4: 1 of 2 passed. The second failure could not be
repeated because Sarvam credit ran out, so it is unconfirmed. The team's live demo runs at STOP 4 passed.

FAQ answers (not prep guides) come from Qdrant: passages scored below 0.38 are not used and the
receptionist says it does not know (scenario I07).

### Journey 3: Barge-in, urgent escalation, cardiac clarification, staff acknowledgement

| Step | What happens | Guarantee |
|---|---|---|
| 1 | Receptionist is reading out times; caller cuts in mid-sentence | Silero VAD lets the caller interrupt after 0.3 s; `/call` shows "You interrupted, listening" |
| 2 | Caller says "mujhe seene mein dard ho raha hai" (chest pain) | Gate fires on the **partial** transcript; speech stops; no LLM is consulted |
| 3 | Any proposal is invalidated; no booking can commit | Urgent escalation locks the journey; routine mutations return 423 |
| 4 | Caller hears the fixed script: call **112** now, an urgent request was sent, "you are not connected to anyone yet" | `scripts.py`; self-harm gets 112 plus the **14416** counselling line |
| 5 | Urgent card at the top of `/dashboard`; staff press **Acknowledge** → "Acknowledged, caller not connected" | Only staff can acknowledge or close |
| 6 | If nobody acknowledges in 60 s: **"UNACKNOWLEDGED: no response in time"** and the caller is told again to call 112 | Real 60 s timer, tested |
| 7 | The server does not end the call while the escalation is open | Closing logic is not reached |

Vague or denied cardiac phrases are not assumed safe: "heart problem" or "chest pain nahi hai" gets one
direct question; an unclear answer escalates; a clear "no" lets the booking continue (scenario A07).
Words the caller began before that question was played never count as its answer.

Evidence: U01 (chest pain mid-booking), U02 (breathing, Hinglish), U04 (unconscious relative, Hindi), U09
(self-harm script), D01 (asks for a human), D06 (nobody answers the handoff) pass; U02, U04, U09, D01 and
D06 used **0 LLM requests**. Synthetic-speech voice check: PASS. `scripts/check_dashboard.py`: 18/18,
including a real 60 s timeout.

---

## 4. Safety, privacy and data integrity guarantees

### What is deterministic and what uses the LLM

| Decision | Deterministic server code (zero LLM) | LLM |
|---|---|---|
| Red flags | `red_flag_gate.py`: 74 escalate/clarify rules plus 24 "suspect" rules that always ask a question; English, Devanagari Hindi and Hinglish; runs on every partial and final, and again before a booking commits | May add an escalation via `request_staff`; cannot cancel one |
| Response to an open urgent escalation | Fixed status script; no other step runs | Not called |
| Medical advice requests | `advice_gate.py` refusal; output guard removes drug or dose names | Not called for the refusal |
| Free times | `_t_find_slots`; the LLM may not state availability | Picks department and day |
| Booking, reschedule, registration, SMS | Commit only after the caller's own yes, in one transaction | Can only propose |
| Read-backs, yes/no, consent, phone number, picked time, goodbye | Server-held questions and parsers | Not called |
| Identity | HMAC phone lookup, simulated OTP, 300 s expiry, 3 attempts, 3 challenges per 15 min | Calls `identify_caller` only |
| FAQs | Retrieval cutoff 0.38; below it, "I don't know" | Phrases the answer from retrieved passages |
| Prep guides | Approved text read by ID with `doc_id` | Picks the procedure ID |
| Emergency wording | Fixed 112 / 14416 scripts | Never |

Gate decisions are `ESCALATE`, `CLARIFY` (negated or vague phrase: ask directly) and `CLEAR`. `CLEAR`
means "no rule fired", not "medically safe". Categories: chest pain, breathing, stroke, unconscious,
seizure, pregnancy bleeding, heavy bleeding, allergic swelling, poisoning, self-harm, heart concern,
distress, request for a human.

Phase 4 additions (commit `855f967`): denied poisoning phrases ("bachche ne kuch galat nahi khaya") are now
asked about instead of cleared, and "galti se dawai ki puri strip kha li" now escalates, while "sugar test
strips khatam ho gayi" stays clear. The gate's answer is unchanged on all 173 caller lines in the
scenario and regression runs.

### Privacy

- **Phone numbers** are stored only as a keyed HMAC; the number lives in call memory and the LLM sees
  `[PHONE]`. Other digit runs become `[NUMBER]`.
- **OTPs** are derived from the challenge ID with a server key, so they are never stored. They are typed
  into a modal, never spoken by the system, never sent to the LLM, and never written to logs, audit
  events or the dashboard. Spoken digits during verification are masked and the caller is asked not to
  say the code. Limit: audio of a code said aloud anyway would still reach Sarvam STT.
- **Lookup is not authentication.** Phone or UHID only locates a record; only a passed OTP (or registering
  in this call) sets `verified_until`.
- **Allowlist and masking.** Every audit row, log line and WebSocket event passes `filter_details` (a
  field allowlist with a shape check) and `pii_masker.py`. Caller words, transcripts and tool arguments are
  not written to audit or the dashboard. Names appear masked ("A*** V***").
- **Captions** on `/call` are not saved. There is no audio recording code anywhere.
- **Data leaving the PC:** caller audio (Sarvam STT), reply text (Sarvam TTS), redacted conversation and
  tool results (Sarvam LLM; Gemini only on failure). Postgres, Redis, Qdrant, LiveKit and embeddings are
  local.
- **Not yet protected:** names spoken by the caller reach the LLM and are stored in plain text; column
  encryption, database roles and retention are deferred. DPDP-informed prototype patterns; full legal and
  vendor review required before production.

### Double-booking prevention

Postgres row locks (`FOR UPDATE`), a fixed lock order, a partial unique index on active appointments per
slot, idempotency keys and optimistic journey versions. Redis holds only reduce collisions in what is
offered; correctness does not depend on Redis. Scenario B08 (two callers confirm the same slot at once)
and S05 (booking with Redis down) pass.

---

## 5. Verification and benchmark results

### Automated tests

| Check | Result | Source |
|---|---|---|
| `pytest backend/tests`, against real Postgres (not SQLite or mocks) | **456 passed**, 0 failed, 0 skipped (12 Dec, before commit `855f967`) | `BUILD_PLAN.md` |
| of which `test_safety_gate.py` | 128 tests, all passing | `pytest --collect-only` |
| `scripts/check_dashboard.py` | 18/18, including a real 60 s timeout | `BUILD_PLAN.md`, `PRODUCT_BRIEF.md` |

The 128 safety-gate tests are fixed examples written alongside the rules. They are **not** a measure of how
many real emergencies the gate catches; the phrase sets below are.

### End-to-end text scenarios

| Metric | Result |
|---|---|
| Latest run (run 14, 10 Dec 15:40 IST) | **23/23 passed**, backup LLM used **0** times |
| Scope | 23 of the 55 scenarios in `PROJECT_SPEC.md`; the other 32 are deferred |
| Scenarios handled with 0 LLM requests | U02, U04, U09, A04, D01, D06 |
| Regression set (problems found in live calls) | 5/5, twice |
| Full history (14 runs) | Every run is kept, failures included. Sarvam runs: 23/23 six times, 22/23 three times. Gemini-only runs: 12/23, 19/23, 6/23 |

Scenarios run as text through the real orchestrator, mock HIS, Postgres and model; the caller is simulated
by fixed rules. Text-run times are not voice latency.

### Red-flag gate on phrase sets

Phrases are model-written, not from real calls. `dev` was used for tuning (optimistic); `sealed` was not.

| Set | Phrases | Escalated | Asked directly | Let through (missed) |
|---|---|---|---|---|
| Sealed, real red flags | 60 | 47 | 8 | **5** |
| Sealed, negated red flags | 10 | 0 | 10 | 0 |
| Sealed, routine | 50 | 3 (false alarm) | 5 | 42 |
| Dev, real red flags | 151 | 120 | 31 | 0 |
| Dev, negated red flags | 10 | 0 | 10 | 0 |
| Dev, routine | 88 | 1 | 3 | 84 |

Headline: on unseen phrases the rules missed **5 of 60** red flags and interrupted **8 of 50** routine
requests. The LLM is a second net that can add an escalation, but that is not measured separately.

### Voice latency (real voice turns)

108 voice turns on 10 Dec (synthetic-speech checks and the team's live calls; the log does not separate
them), browser and servers on one PC. 38 replies were interrupted by the caller.

| Stage | Turns | Median | p95 | Target p95 | Result |
|---|---|---|---|---|---|
| End of speech → sound in the browser (`total_ms`) | 70 | **1,662 ms** | 2,156 ms | < 1,500 ms | **MISSED** |
| Start of speech → first partial transcript | 103 | 895 ms | 2,025 ms | < 300 ms | **MISSED** |
| End of speech → final transcript | 107 | 950 ms | 1,201 ms | – | – |
| Safety step (rules + HIS record) | 108 | 59 ms | 95 ms | – | – |
| LLM | 54 | 288 ms | 823 ms | – | – |
| Whole server turn | 102 | 237 ms | 721 ms | – | – |
| Reply ready → agent starts speaking | 90 | 154 ms | 379 ms | – | – |

Where the time goes: the final transcript arrives a median **950 ms** after the caller stops (silence wait
plus recognition). Our own server turn is a median 237 ms. `total_ms` compares the browser and worker
clocks, so it is valid only with both on one PC; a phone network would add delay.

---

## 6. Honest prototype limitations and Round 3 roadmap

### What is real and what is simulated today

| Area | Real | Simulated or missing |
|---|---|---|
| Voice | Real microphone audio over WebRTC, real Sarvam STT, TTS and LLM | No phone line: no PSTN or SIP. The caller uses Chrome on the demo PC |
| Hospital system | Real Postgres transactions, locking and idempotency | The HIS is our own mock; no adapter to a real HIS |
| Messages | Outbox rows with server-built text | **SIMULATED**: no SMS or WhatsApp is sent; no WhatsApp channel exists |
| OTP | Real code checks, expiry and attempt limits | Code shown in an on-screen "phone", not delivered by SMS |
| Transfer to a nurse | Real escalation rows, real 60 s deadline, real acknowledgement | Nobody is connected; every escalation says `SIMULATED_REQUEST_NOT_CONNECTED` |
| Visit stages | Real token sequence per doctor and day | Check-in and completion are staff button clicks |

### Known gaps

- **Latency misses both targets:** about 1.66 s median and 2.16 s p95 end of speech to audio, against a
  1.5 s p95 target. Shortening the silence wait is faster but cuts off callers who pause.
- **Scenario coverage:** 23 of 55. Deferred: B02, B04, B05, B06, B09, R02, R06, R07, R08, R10, U03, U05,
  U06, U07, U08, U10, A01, A02, A03, A05, A06, I01–I06, D02–D05, S04.
- **Rules miss some emergencies:** 5 of 60 on the sealed set; all test phrases are synthetic; the 112 and
  14416 wording is team-approved, not clinically reviewed.
- **Hindi:** the team reports the Hindi lines were reviewed for STOP 4. Hinglish with real voices has been
  tried only in the team's own calls, not systematically.
- **Backup LLM is not dependable:** Gemini failed every time it was needed in eval run 6 (503s and timeouts
  on the free tier). If Sarvam is down, callers hear a fixed "trouble right now" reply; safety rules still run.
- **Single process:** call sessions and the event bus are in memory; a backend restart drops live calls
  (journeys, bookings and escalations stay in Postgres). No resume across calls (R10).
- **Not built:** staff "redirect" of an escalation, spoken-only post-visit follow-up (no message sent),
  audit filters on the dashboard, per-person staff login (one shared token), load testing.
- **Cost dependency:** voice needs internet and Sarvam credit; the LLM is limited to 60 requests a minute.

### Plan for the 24-hour Grand Finale (proposed, none of it started)

Ordered by what most improves safety and the demo; each item has a check that proves it.

| Block | Work | Proof of done |
|---|---|---|
| Hours 0–4 | **Latency:** tune the silence wait per language, start TTS on the first sentence, trim the server turn | p95 end of speech → audio measured on ≥ 50 turns, reported against 1,500 ms |
| Hours 4–9 | **Safety coverage:** build the deferred urgent scenarios (U03, U05–U08, U10) and fix the 5 sealed misses without tuning on the sealed set; write a new sealed set | Missed red flags on a fresh sealed set; routine interruption rate |
| Hours 9–13 | **Resilience:** fix the Gemini backup path (or a second Sarvam route); reconnect after a dropped call (R10) | Scenario run with the main LLM switched off; R10 passes |
| Hours 13–17 | **Staff workflow:** escalation redirect, audit filters, per-person staff identity in the audit | `check_dashboard.py` extended and passing |
| Hours 17–21 | **More scenarios:** remaining booking, reschedule, info and dispatch scenarios (B02–B09, R02–R08, I01–I06, D02–D05) | Scenario count and pass rate from `eval/runner.py` |
| Hours 21–24 | Regenerate `EVALUATION_REPORT.md`, rehearse three live journeys, record a fresh backup video | Report generated from stored results only |

Telephony (SIP), a real HIS adapter and real SMS/WhatsApp need vendor accounts, consent flows and legal
review, so they belong to the pilot stages in `PRODUCT_BRIEF.md`, not to a 24-hour build.

---

## 7. Panel Q&A cheat sheet

**1. What stops the LLM from booking the wrong slot or inventing a confirmation?**
The LLM has no commit tool. It can only create a pending action for an exact patient, slot, doctor and
time. The server reads it back, parses the caller's own "yes", re-runs the safety gate, and commits in one
locked Postgres transaction. An output guard replaces any reply that claims an outcome that did not
happen. Scenarios B07, B08 and B10 test this.

**2. What if your safety rules miss an emergency?**
They do sometimes: 5 of 60 unseen synthetic red-flag phrases were let through. Three nets reduce this:
vague or denied symptoms always get a direct question, the LLM can add (never remove) an escalation, and
every urgent script tells the caller to call 112 and that they are not connected to anyone. Before any pilot, the rules need clinician review and
de-identified real phrases; that is stage 1 of our production plan.

**3. Why rules instead of the LLM for safety?**
Rules are fast (59 ms median including the database write), predictable, testable line by line (128 gate
tests) and run on partial transcripts before the LLM is even called. An LLM can be talked out of a
decision or time out; a regex cannot. The cost is recall, which we measure and publish.

**4. How do you prevent double booking?**
Postgres is the only source of truth: `SELECT … FOR UPDATE` on the slot, a fixed lock order, a partial
unique index on active appointments per slot, and idempotency keys on every write. Redis only holds slots
for 120 s so callers are not offered the same time; with Redis stopped, two concurrent bookings still give
exactly one success (tested).

**5. Your latency misses the target. Is this usable?**
Not yet at target: about 1.66 s median and 2.16 s p95 from end of speech to audio, against 1.5 s p95. Most
of it (950 ms) is waiting for the final transcript; our server turn is 237 ms. The caller can interrupt at
any time, and red flags act on partials, so urgent handling does not wait for that delay. Latency is the
first block of our finale plan.

**6. Where does patient data go, and what about DPDP?**
Audio and reply text go to Sarvam; redacted conversation goes to the LLM. Phone numbers are HMAC-hashed and
replaced before the LLM; OTPs never reach speech, logs, the LLM or the dashboard; audit is allowlisted,
masked and append-only. Names are still plain text and data leaves the hospital network, so this is a
DPDP-informed prototype, not a compliant product; a legal and vendor review comes before any pilot.

**7. What happens when Sarvam or the hospital system goes down?**
HIS calls have a 3 s timeout and retry once only when repeating is safe (reads, or writes with an
idempotency key). Two failures in a row open a ROUTINE handoff to the front desk; a failure mid-
reschedule rolls back and keeps the original booking (S03, R03). If the LLM fails, the backup model is
tried; it is unreliable on the free tier today, so the caller hears a fixed "trouble right now" reply.
Safety rules are local and keep running.

**8. Does it really transfer callers to a nurse, and can it run on a real phone line?**
No transfer happens today, and the system never says it did: every escalation tells the caller "you are
not connected to anyone yet" and is marked `SIMULATED_REQUEST_NOT_CONNECTED` on the dashboard. The call
runs in a browser over WebRTC; a phone line needs SIP telephony, a staffed escalation desk and a real HIS
adapter, which are stages 2–3 of our production path (shadow pilot, then limited live pilot).
