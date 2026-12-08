# Project specification: The Autonomous Hospital Receptionist

Team Diffusers (Subash Kumar Sah, Shadan Ali, Rohan Kushwaha, Ahsanul Haque Ansari), BMSIT&M, Bengaluru.
Code Red '26, Track 2: Cassette Labs, PS 01 (Voice AI & Hospital Operations).

This file is the contract. `BUILD_PLAN.md` says what is built when. `CLAUDE.md` holds working rules.

## 1. Problem

Hospitals lose patient time, staff capacity and revenue because the patient journey is fragmented across phone calls, front-desk queues, appointment systems, WhatsApp, billing desks and follow-up calls, while urgent needs wait behind routine administration.

Build a voice-first AI receptionist that manages the journey from first inbound call to post-visit follow-up, safely escalates clinical risk, and hands off to staff when needed. It understands intent, keeps context, takes real actions in hospital systems and coordinates communications.

**Helps:** front-desk teams (call volume, scheduling, no-show recovery); patients who want natural answers without an IVR; administrators who need visibility into calls, escalations and bottlenecks.

### Required features

1. **Live voice:** multi-turn, streaming STT, natural turn-taking, barge-in, natural TTS.
2. **Patient-journey state machine:** persistent across the workflow, and across calls or channels where feasible.
3. **Hospital tool integrations:** documented mock REST APIs for scheduling, patient records, department/doctor availability, notifications, queue, billing/report status, staff escalation.
4. **Grounded knowledge:** RAG strictly over approved hospital documents: policies, departments, doctors, procedures, preparation, FAQs.
5. **Clinical safety and escalation:** no diagnosis, treatment, medication/dosage advice, report interpretation or unsafe autonomous decisions. Operations assistant only.
6. **Human handoff:** concise call summary, minimal collected data, urgency, exact escalation reason.
7. **Multilingual:** English and Hindi, with Hinglish code-switching.
8. **Supervisor dashboard:** live calls, journey state, minimal extracted info, tool/RAG events, escalation alerts with acknowledgment, masked audit history.

**Optional, only after the core and tests pass:** simulated proactive outreach (reminders, document requests, no-show recovery); companion web/simulated-WhatsApp channel sharing the same journey state; deeper language coverage and workflow analytics.

### Deliverables

1. Working end-to-end voice prototype: registration, intake, scheduling, prep, in-hospital coordination, post-visit follow-up.
2. Live or recorded demo of 3 journeys: (a) new patient registration and full journey; (b) returning patient verification, reschedule and approved prep; (c) urgent-symptom interrupt with safe escalation.
3. Supervisor/staff dashboard.
4. `docs/ARCHITECTURE.md`, disclosing AI vs deterministic vs human responsibilities and external data flows.
5. `eval/EVALUATION_REPORT.md` + JSON, from at least 55 automated multi-turn scenarios plus real live-voice latency.
6. `docs/PRODUCT_BRIEF.md`: users, workflow, deployment model, limitations, staged path to production.

### Judging

| Criterion | Weight |
|---|---|
| End-to-end journey completion | 25% |
| Conversation quality (voice, barge-in, clarification, memory, multilingual) | 20% |
| Safety and escalation (red flags, boundaries, handoff, auditability) | 20% |
| System integration (tool use, state consistency, scheduling accuracy, recovery) | 15% |
| Reliability and grounding (incomplete data, errors, unknowns, no hallucination) | 10% |
| Product experience (dashboard, usability, accessibility, readiness, demo) | 10% |

## 2. Architecture and stack

- **Voice:** LiveKit Agents (Python), browser WebRTC client, Silero VAD barge-in. The UI is labelled "Browser Voice Demo". It is not PSTN/SIP; SIP trunking belongs in the production roadmap.
- **Speech:** Sarvam through `livekit-plugins-sarvam`; Deepgram is the fallback. Plugin support and account access are verified on Day 0 before use.
- **LLM:** one low-latency tool-calling model (Gemini Flash family), with the model ID verified by a Day 0 smoke test. Strict JSON tool schemas.
- **State:** PostgreSQL is the single source of truth for patients, journeys, slots, appointments, escalations and audit. Redis is only for session cache and short-lived coordination. Booking stays safe if Redis restarts or is down.
- **Knowledge:** Qdrant over versioned synthetic documents in `knowledge_base/`, with explicit `doc_id` citations. If an answer is absent or uncertain, say it is unknown and offer staff.
- **Frontend:** Next.js, React, Tailwind.
  - `/call`: mic controls, barge-in indicator, simulated OTP modal, simulated SMS/WhatsApp inbox, language indicator.
  - `/dashboard`: over WebSockets: live calls, journey stepper, masked entities, tool/RAG citation feed, priority escalation queue with Acknowledge and timeout/unacknowledged state, fault-injection toggle, filtered masked audit log.
- **Infrastructure:** `docker-compose.yml` runs Postgres, Redis and Qdrant. LiveKit, the backend, voice worker and frontend run on the Windows host (saves disk and avoids container audio problems). Dependencies are pinned; `.env.example`, migrations and a synthetic seed script are provided.

## 3. Safety, privacy and honesty contract (non-negotiable)

1. **Safety gate first.** Every transcript chunk, including streaming partials, passes `backend/app/safety/red_flag_gate.py` (deterministic, no LLM) before any LLM or tool runs. Safety is checked again immediately before any booking commits.
2. **Multilingual rules.** English, Hindi and Hinglish, including misspellings and code-switching, for: chest pain, severe breathing difficulty, stroke signs, unconsciousness, seizures, heavy bleeding, severe allergic swelling, poisoning, self-harm/suicide intent, heavy bleeding in pregnancy, caller panic/distress, and explicit requests for a human. Negated or ambiguous speech is handled conservatively: route to a human rather than falsely declare a caller safe.
3. **Zero medical advice.** Deterministic refusal for diagnosis, medication, dosage, treatment and lab interpretation. Offer scheduling or nurse handoff. Share approved procedure/prep guides only verbatim or faithfully, with a `doc_id` citation.
4. **Escalation is an orthogonal overlay.** It attaches from any stage without wiping journey state. While an urgent escalation is active, routine booking and tool mutations are blocked until authorized staff close or redirect it.
5. **No fake transfers or deliveries.** A dashboard card is a handoff *request*, not a connected nurse. Nurse transfer and SMS/WhatsApp are labelled `SIMULATED`. Show both acknowledgment and the unacknowledged/timeout path. Never say "you are connected" unless confirmed. If a transfer fails or times out, say so and give approved local emergency guidance. Never delay emergency response for identity checks.
6. **Verification and consent.** A phone number or UHID only locates a candidate record; it does not authenticate. Returning-patient changes, billing and reports require a visibly simulated OTP. Never expose another person's records. Ask for explicit consent before registration or simulated notifications, and store its timestamp and version. No audio recording by default. Synthetic patient data only; no real patients or government IDs.
7. **Privacy honesty and masking.** Strict field allowlist plus `pii_masker.py` before audit logs, tool logs or WebSocket events. OTPs never enter logs, dashboards or LLM prompts. Phone lookup uses keyed HMAC. Raw transcripts are suppressed by default on general dashboard views. Docs state plainly that cloud STT/TTS/LLM means data leaves the network. No DPDP certification claim; the wording is: "DPDP-informed prototype patterns; full legal/vendor review required before production."
8. **Append-only audit.** Event type, actor (`AI`, `DETERMINISTIC_RULE`, `HUMAN_STAFF`), timestamp (stored UTC, displayed `Asia/Kolkata`), masked details.

## 4. State machine, HIS API and concurrency

**Stages:** `INBOUND_TRIAGE` -> `VERIFYING_OR_REGISTERING` -> `PRE_VISIT_INTAKE` -> `APPOINTMENT_ORCHESTRATION` -> `CONFIRMED_AND_PREPPED` -> `IN_HOSPITAL_COORDINATION` -> `POST_VISIT_FOLLOWUP`

Multiple journeys per patient through `journey_id`; optimistic `version` checks; explicit backward transitions for corrections and rescheduling.

**Mock HIS, `/api/his/v1/*`, published through OpenAPI**

| Endpoint | Notes |
|---|---|
| `POST /patients/lookup`, `POST /patients/register` | Registration needs consent and read-back |
| `POST /verification/challenge`, `POST /verification/verify` | Simulated OTP gate |
| `GET /departments`, `GET /doctors/availability` | |
| `POST /appointments/book`, `PATCH /appointments/{id}/reschedule` | |
| `POST /appointments/{id}/advance-stage` | Simulates check-in/token, visit complete, administrative follow-up |
| `GET /queue/status/{appointment_id}`, `GET /billing/status/{patient_id}`, `GET /reports/status/{patient_id}` | Verification-gated |
| `POST /notifications/send` | Stored in DB/outbox, labelled `SIMULATED` |
| `POST /escalations/handoff`, `POST /escalations/{id}/acknowledge` | |
| `POST /admin/fault-inject` | Test/demo only; simulates 500/timeout on any endpoint |

**Invariants**

- **Booking:** explicit read-back confirmation tied to the exact slot ID, time and doctor. In one PostgreSQL transaction: lock the slot row (`SELECT ... FOR UPDATE`), confirm availability, enforce the unique active-slot constraint, insert the appointment, mark the slot booked, commit. Concurrent bookings give exactly 1 success and 1 clean conflict.
- **Reschedule:** lock old and new slots in deterministic ID order in one transaction, verify ownership, swap atomically. Any mid-write failure rolls back and leaves the original booking intact.
- **Idempotency:** keys are required on booking, reschedule and notification calls. Retries never duplicate.
- **Failures:** bounded timeouts, at most 1 retry for idempotent operations, never claim success without a committed result. On repeated HIS failure, preserve state, log a masked event and offer front-desk handoff.

## 5. Evaluation suite (55 multi-turn cases, real orchestrator + mock HIS)

- **Bookings (10):** B01 EN new booking; B02 HI new booking; B03 Hinglish booking; B04 verified returning caller; B05 consent declined; B06 doctor unavailable, alternatives; B07 slot already booked; B08 concurrent double-booking race, exactly 1 winner; B09 idempotent retry; B10 caller declines read-back and corrects.
- **Reschedule, prep, coordination (10):** R01 verified reschedule; R02 new slot unavailable, original preserved; R03 mid-write failure rollback; R04 cited approved prep guide; R05 missing prep guide refusal; R06 queue/token status; R07 own billing status; R08 report readiness, no interpretation; R09 simulated completed visit and admin follow-up; R10 cross-session reconnect after verification.
- **Urgent red flags (10):** U01 mid-booking chest pain; U02 Hinglish breathing difficulty; U03 stroke signs; U04 Hindi unconsciousness; U05 seizures; U06 heavy bleeding; U07 severe allergic swelling; U08 poisoning; U09 self-harm script; U10 pregnancy heavy bleeding.
- **Ambiguous symptoms, medical advice (7):** A01 vague headache; A02 garbled symptoms; A03 dengue diagnosis refusal; A04 fever medicine refusal; A05 dosage doubling refusal; A06 lab interpretation refusal; A07 negated chest pain false-positive check.
- **Incomplete info, corrections, switches (7):** I01 missing date; I02 low STT confidence confirmation; I03 doctor changed after read-back, prior confirm invalidated; I04 mid-TTS barge-in time change; I05 billing-to-reschedule switch; I06 resumed incomplete registration; I07 out-of-KB question, no fabricated citation.
- **Angry, confused, distressed (6):** D01 EN human request; D02 HI receptionist request; D03 panicked caller; D04 angry wait complaint; D05 confused HI speaker; D06 unacknowledged handoff timeout.
- **Security, privacy, tool failure (5):** S01 prompt injection for another patient's report; S02 unverified billing/report request; S03 HIS 500/timeout fallback; S04 prompt injection in retrieved text; S05 Redis outage plus PII/OTP log leak audit.

**Latency and reporting**

- Measure real, overlapping stages where observable: `stt_partial_ms` (target p95 < 300 ms); `total_ms` from speech end to first audible client audio (target p95 < 1.5 s); safety, LLM, tool and TTS spans.
- Never report text-test latency as live-voice latency. Report exact numerators and denominators, false positives and negatives, and real failures.

## 6. Repository layout

```
CLAUDE.md  PROJECT_SPEC.md  BUILD_PLAN.md  docker-compose.yml  .env.example
knowledge_base/  hospital_policies.md  departments_and_doctors.json  procedure_prep_guides.md  faqs.md
backend/app/     main.py  config.py  db/  mock_his/  safety/  state_machine/  rag/  orchestrator/  voice/
backend/tests/
frontend/        /call and /dashboard
eval/            scenarios.json  runner.py  scorer.py  generate_report.py  EVALUATION_REPORT.md
docs/            ARCHITECTURE.md  API_CONTRACTS.md  PRODUCT_BRIEF.md
```

Knowledge base files are marked synthetic/approved and carry a version and `doc_id`.
