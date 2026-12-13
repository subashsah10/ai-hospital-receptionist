# Architecture

Voice-first hospital receptionist prototype. Team Diffusers, Code Red '26, Track 2, PS 01.
Synthetic data only. This file describes what is built in this repository, not the full spec.
Where `PROJECT_SPEC.md` and the code differ, the code and `BUILD_PLAN.md` win.

## 1. Components

```
 Browser on this PC (Chrome)                     Windows host                          Cloud (leaves this PC)
 +----------------------+   WebRTC audio   +----------------------+
 | /call   (Next.js)    |<---------------->| LiveKit server       |
 | /dashboard           |                  | 1.13.11, native,     |
 +----------+-----------+                  | bound to 127.0.0.1   |
            |                              +----------+-----------+
            | HTTP /api/* (Next rewrite)              | room audio
            | WS /ws/staff (direct to :8000)          v
            |                              +----------------------+  caller audio  +---------------------+
            |                              | Voice worker         |--------------->| Sarvam STT          |
            |                              | LiveKit Agents 1.9.1 |<-- partials ---| saaras:v3-realtime  |
            |                              | Silero VAD, local    |  reply text    +---------------------+
            |                              | red-flag check       |--------------->| Sarvam TTS          |
            |                              +----------+-----------+<--- audio -----| bulbul:v4-flash     |
            |                                         | HTTP /api/calls/{id}/*     +---------------------+
            v                                         v
 +------------------------------------------------------------+  redacted text  +---------------------+
 | FastAPI backend :8000, one process                         |---------------->| Sarvam LLM (main)   |
 |  calls.py -> Engine (orchestrator) -> LLM adapter          |                 | sarvam-105b-conv.   |
 |  safety/: red_flag_gate, advice_gate, pii_masker           |  only if main   +---------------------+
 |  mock HIS /api/his/v1, called in-process (ASGI transport)  |  fails -------->| Gemini Flash Lite   |
 |  event bus -> /ws/staff                                    |                 | (backup)            |
 +------+-------------------+------------------+--------------+                 +---------------------+
        v                   v                  v
  Postgres 17          Redis 7            Qdrant 1.15 (+ local fastembed model)
  source of truth      advisory holds     FAQ, policy, department passages
  +------ Docker Desktop: these three only, ports bound to 127.0.0.1 ------+
```

- LiveKit runs natively on Windows (`scripts/livekit.ps1`). In Docker it made Docker Desktop's port
  forwarding hang for every container (Day 0, `BUILD_PLAN.md`). It uses this PC's Wi-Fi address for media.
- The backend calls its own mock HIS over HTTP routes inside the same process, with a service token.
- `scripts/stack.ps1` starts LiveKit, the backend (`uvicorn --host 127.0.0.1`), the worker and Next.js.

## 2. One caller turn

```
 caller speaks
   -> Sarvam STT partial      -> worker: red_flag_gate.evaluate() on EVERY chunk, locally
        urgent?  yes -> stop TTS now (session.interrupt) -> POST /partial -> journey SAFETY HOLD
                        (hold becomes an escalation if no final arrives: worker 2.5 s, backend sweeper 4 s)
   -> Sarvam final (pieces split by a pause are joined) -> POST /api/calls/{id}/turn
   -> Engine.turn (backend/app/orchestrator/engine.py), fixed order:
        1. redact: phone -> [PHONE], other digit runs -> [NUMBER]; phone kept in memory only
        2. red_flag_gate via HIS /safety/utterance (clarify / escalate / clear), writes the overlay
        3. open urgent escalation? -> fixed status script; nothing else runs
        4. advice_gate -> fixed refusal for diagnosis, medicine, dosage, treatment, lab meaning
        5. server-handled steps, no LLM: goodbye / hang-up question, yes-no to a server-held
           question (read-back, registration consent, SMS), phone just given -> identify,
           caller picks one of the times just read out -> propose
        6. LLM (Sarvam), at most 4 steps and 3 tool calls per step, strict Pydantic arguments
        7. tools -> HIS client (3 s timeout, 1 retry for GETs and keyed writes) -> HIS -> Postgres
        8. output guard: replaces replies that claim an outcome, deny free times, or name a drug or dose
   -> reply text -> Sarvam TTS -> LiveKit -> browser. Silero VAD lets the caller interrupt (0.3 s).
```

Voice and the text eval runner call the same `Engine.turn`. Text runs do not measure voice latency.
`preemptive_generation` is off in the worker, so no reply is generated before the gate runs.

## 3. Who decides what

Audit rows carry one of these actor labels (`db/models.py`, `Actor`).

| Responsibility | AI (LLM) | DETERMINISTIC_RULE (server code) | HUMAN_STAFF |
|---|---|---|---|
| Understand intent, pick department, day, time | Yes | Language detection, Hinglish word list | |
| Read out free times | | Yes (`_t_find_slots`; LLM may not state availability) | |
| Propose a booking or reschedule | Calls `propose_appointment` | Read-back text, pending action, yes/no parsing | |
| Commit a booking, reschedule, registration, notification | Never | Yes, only after the caller's own yes | |
| Identify caller | Calls `identify_caller` | Phone HMAC lookup, simulated OTP, expiry, attempt limit | |
| Red flags | May add an escalation (`request_staff`) | `red_flag_gate.py`, clarifying question, hold timeout | |
| Close or lower an escalation | No tool exists | | Acknowledge, close |
| Medical advice | Never | `advice_gate.py` refusal, output guard | |
| FAQs and policies | Phrases answer from retrieved passages | Score cutoff 0.38; below it says "unknown" | |
| Prep guides | Picks the procedure ID | Text read from approved file, with `doc_id` | |
| Emergency wording (112, 14416) | | Fixed scripts (`scripts.py`) | Team approved the numbers |
| Visit check-in, token, completion | | Token sequence per doctor and day | Clicks "Visit update" (simulated) |
| Ending the call | Calls `finish_call` | Asks before hanging up; never while urgent is open | |

One narrowing of the LLM's escalation power: after a caller has denied acute heart symptoms, the server
asks the model once per turn to reconsider an URGENT `request_staff` with a heart-type reason. A second
call in the same turn goes through (`_t_request_staff`).

Open question: some actor labels follow the endpoint, not who chose the action. For example
`ACTION_PROPOSED` is labelled AI even when the server proposed a time the caller picked without the model.

## 4. Booking, locking and idempotency

- **Pending action.** `POST /pending-actions` stores the exact patient, slot, doctor and start time, with a
  300 s expiry. A partial unique index allows one live proposal per journey; a new one invalidates the old.
- **Confirmation.** The caller's own words go to `/confirm`. `parse_yes_no` must return an unambiguous yes;
  anything else invalidates the proposal. The red-flag gate runs again on those words first.
- **Book, in one transaction:** claim the idempotency key, lock the journey, refuse if an urgent escalation
  or safety check is open, check the action is CONFIRMED, unexpired and for the verified patient, lock the
  slot (`SELECT ... FOR UPDATE`), check doctor and time still match, re-run the red-flag gate on the latest
  words, insert the appointment, mark the slot booked, store the response, commit. Success is returned
  only after commit. A partial unique index on active appointments per slot is the last defence.
- **Reschedule:** journey, then appointment `FOR UPDATE`, then both slots in ascending ID. A fault injected
  mid-write rolls back and leaves the original booking (tested).
- **Lock order everywhere:** journey, then appointment, then slots by ascending ID. Escalations lock the
  journey too, so an urgent interrupt and a booking commit cannot pass each other.
- **Idempotency.** Book, reschedule and notification send require an `Idempotency-Key` header. Same key and
  same body returns the stored result with `replayed: true`; same key with a different body returns 422.
- **Optimistic version.** `journeys.version` rejects a write based on a stale read (409 `JOURNEY_CHANGED`).
- **Redis.** Only advisory slot holds (120 s) so two callers are not offered the same time. Every Redis call
  fails open with a 0.3 s timeout. Phase 1 tests: two concurrent bookings give exactly one success, also
  with Redis stopped.

## 5. Escalation overlay

- Escalation is not a stage. `journeys.safety_state` is `NONE`, `HOLD` (red flag in a partial) or
  `CLARIFYING` (a direct question was asked). Escalations are rows with urgency `URGENT` or `ROUTINE`.
- Opening an urgent escalation invalidates any live proposal and never changes `journeys.stage`.
- While an urgent escalation is open, or a hold or clarifying question is active, every routine mutation
  returns 423. Only staff can close an urgent escalation.
- A negated or vague phrase ("chest pain nahi hai", "heart problem") gets a direct question. An unclear
  answer escalates. Words the caller began before our question was played never count as its answer.
- The caller always hears that this is a request and that they are not connected. Staff have 60 s to
  acknowledge; after that the dashboard shows UNACKNOWLEDGED and the caller is told to call 112.
- The server never ends a call while an urgent escalation is open: the closing logic is not reached.
- Two HIS failures in a row open a ROUTINE `HIS_FAILURE` handoff to the front desk.

## 6. Privacy and masking

- **Phone numbers** are stored only as a keyed HMAC. The number itself lives in the call's memory and is
  replaced by `[PHONE]` before the LLM sees the text.
- **OTP.** The code is derived from the challenge ID with a server key, so it is never stored. It is shown
  in the simulated inbox on `/call` and typed into a modal that posts to `/verify`. The LLM sees only
  "[typed a code on the screen]". Spoken digits during verification are masked and the caller is told not
  to say the code aloud. Audio of a code said aloud would still reach Sarvam STT.
- **Lookup does not authenticate.** Phone or UHID locates a candidate; only a passed OTP (or registering
  in this call) sets `verified_until` (30 min).
- **Audit, logs, WebSocket.** Every audit row passes `filter_details` (field allowlist with a shape check per
  field) and `mask_text`. Application logs use a masking formatter. Caller words, transcripts and tool
  arguments are not written to audit or sent to the dashboard. Patient names appear masked ("A*** V***").
- **Append-only audit.** A trigger rejects UPDATE, DELETE and TRUNCATE on `audit_events`.
- **Not masked:** names the caller speaks reach the LLM (and `register_patient` arguments) and are stored in
  plain text in Postgres. Column encryption, database roles and automated retention are deferred.
- No audio recording code exists in the backend, worker or frontend.

## 7. External data flows

Cloud STT, TTS and LLM mean caller data leaves this PC and the hospital network.

| Destination | What is sent | When |
|---|---|---|
| Sarvam STT (`saaras:v3-realtime`, WebSocket) | Caller audio, continuously during a call | Every call |
| Sarvam TTS (`bulbul:v4-flash`) | Every reply text: doctor names, times, read-backs (name, year of birth, last 3 phone digits), bill amounts | Every call |
| Sarvam LLM (`sarvam-105b-conversations`) | System prompt, redacted conversation history, tool results (slots, the caller's own appointments, approved passages) | Most turns |
| Google Gemini (`gemini-3.5-flash-lite` / `gemini-3.1-flash-lite`) | Same as the Sarvam LLM | Only if the main LLM fails, or `LLM_PROVIDER=gemini` |

Nothing else leaves the machine during a call. Postgres, Redis, Qdrant, LiveKit and the embedding model
run locally. Downloads at setup (LiveKit binary, fastembed model, packages) send no caller data.
Open question: we have not checked whether the LiveKit Agents framework sends any telemetry by default.

DPDP-informed prototype patterns; full legal/vendor review required before production.

## 8. Known limits of this design

- One backend process: call sessions, fault state and the event bus are in memory. A restart drops live
  calls; journeys, bookings and escalations stay in Postgres. Each call starts a new journey.
- `total_ms` compares the browser's clock with the worker's, so it is valid only with both on this PC.
- See `PRODUCT_BRIEF.md` for measured latency, safety numbers and the full list of limitations.
