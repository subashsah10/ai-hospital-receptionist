# API contracts

Only what exists in code. Sources: `backend/app/mock_his/router.py`, `backend/app/calls.py`,
`backend/app/main.py`, `backend/app/security.py`. All data is synthetic.

## Conventions

- Base URL: `http://127.0.0.1:8000`. The browser reaches `/api/*` through the Next.js rewrite
  (`frontend/next.config.ts`), so it uses one origin. The staff WebSocket connects to `:8000` directly.
- OpenAPI: FastAPI's defaults are not changed in code, so the schema is served at `/openapi.json` and the
  interactive docs at `/docs`. These two paths need no token.
- Errors: `{"detail": {"code": "<STABLE_CODE>"}}`. Messages never echo caller data.
- Shared error codes:

| Status | Code | Meaning |
|---|---|---|
| 401 | `UNAUTHORIZED` | Missing or wrong `X-Service-Token` or `X-Staff-Token` |
| 422 | `INVALID_REQUEST` | Body or query failed validation. Response lists field names only, never values |
| 423 | `URGENT_ESCALATION_ACTIVE` | An urgent escalation is open on this journey; routine changes refused |
| 423 | `SAFETY_CHECK_IN_PROGRESS` | A red-flag hold or clarifying question is active |
| 409 | `JOURNEY_CHANGED` | Optimistic version check failed |
| 409 | `STAGE_NOT_ALLOWED` | The journey stage cannot move that way |
| 404 | `JOURNEY_NOT_FOUND` | Unknown `journey_id` |
| 500 / 504 | `HIS_UNAVAILABLE` / `HIS_TIMEOUT` | Injected fault (demo only) |
| 503 | `HIS_UNAVAILABLE` | Database error |

- Request bodies reject unknown fields (`extra="forbid"`).
- Times are stored in UTC and returned as ISO 8601 with offset. Spoken and displayed times use Asia/Kolkata.

## 1. Mock HIS: `/api/his/v1`, service token

Every route in this section needs `X-Service-Token`. Only the backend's own HIS client holds it; the
browser never calls these routes.

| Method and path | Purpose | Key request fields | Main error codes |
|---|---|---|---|
| `POST /journeys` | Start a journey (one per call) | none | |
| `GET /journeys/{journey_id}` | Stage, version, safety state, `verified`, `urgent_escalation_active` | | 404 `JOURNEY_NOT_FOUND` |
| `POST /safety/utterance` | Run the red-flag gate on one transcript chunk; apply hold, question or escalation | `journey_id`, `text` (max 2000), `is_partial`, `heard_question` (default true) | |
| `POST /patients/lookup` | Says only whether a candidate exists. Returns no patient data | `journey_id`, `phone` or `uhid` | 409 `MULTIPLE_MATCHES_NEED_UHID` |
| `POST /patients/register` | Create a patient after read-back and consent | `journey_id`, `full_name`, `phone`, `year_of_birth`, `language` (`en-IN`/`hi-IN`), `consent_granted: true`, `consent_version`, `read_back_confirmed: true` | 409 `JOURNEY_ALREADY_HAS_PATIENT`, 423 |
| `POST /verification/challenge` | Issue a simulated OTP. Response has `delivery: "SIMULATED"` | `journey_id`, `phone` or `uhid` | 404 `PATIENT_NOT_FOUND`, 409 `MULTIPLE_MATCHES_NEED_UHID`, 409 `JOURNEY_ALREADY_HAS_PATIENT`, 429 `TOO_MANY_CHALLENGES` (3 per 15 min), 423 |
| `POST /verification/verify` | Check the code. Pass sets `verified_until` (30 min) | `journey_id`, `challenge_id`, `code` (6 digits) | 404 `CHALLENGE_NOT_FOUND`, 410 `CHALLENGE_EXPIRED` (300 s), 403 `CODE_INCORRECT`, 403 `TOO_MANY_ATTEMPTS` (3) |
| `GET /demo/inbox/{challenge_id}` | Demo only: the simulated SMS with the code, for the caller's screen | | 404 `NOT_FOUND` outside demo, 404 `CHALLENGE_NOT_FOUND` |
| `GET /departments` | List departments | | |
| `GET /doctors/availability` | Free slots, minus slots held by other journeys in Redis | query: `department_id`, `doctor_id`, `on` (date, Asia/Kolkata; else next 14 days), `journey_id`, `limit` (1-300, default 10) | |
| `POST /pending-actions` | Propose a booking, or a reschedule if `appointment_id` is given. Returns `pending_action_id`, `read_back`, `expires_at` (300 s) | `journey_id`, `slot_id`, `appointment_id` | 403 `VERIFICATION_REQUIRED`, 404 `SLOT_NOT_FOUND`, 409 `SLOT_UNAVAILABLE`, 404 `APPOINTMENT_NOT_FOUND`, 409 `APPOINTMENT_NOT_RESCHEDULABLE`, 423 |
| `POST /pending-actions/{action_id}/confirm` | Takes the caller's actual words. Only an unambiguous yes confirms; anything else invalidates | `journey_id`, `utterance` | 404 `PENDING_ACTION_NOT_FOUND`, 409 `PENDING_ACTION_NOT_LIVE`, 409 `NOT_CONFIRMED`, 423 (also when the words contain a red flag) |
| `POST /appointments/book` | Commit a confirmed booking | header `Idempotency-Key` (8-80 chars); `journey_id`, `pending_action_id`, `latest_utterance` | 409 `READ_BACK_REQUIRED`, 409 `SLOT_UNAVAILABLE`, 403 `VERIFICATION_REQUIRED`, 404 `PENDING_ACTION_NOT_FOUND`, 422 `IDEMPOTENCY_KEY_REUSED`, 423 |
| `PATCH /appointments/{appointment_id}/reschedule` | Move a booking atomically | header `Idempotency-Key`; same body as book | as book, plus 404 `APPOINTMENT_NOT_FOUND`, 409 `APPOINTMENT_NOT_RESCHEDULABLE` |
| `GET /appointments` | The verified patient's own appointments (max 10) | query: `journey_id` | 403 `VERIFICATION_REQUIRED` |
| `GET /queue/status/{appointment_id}` | Status, token number, patients ahead | query: `journey_id` | 403 `VERIFICATION_REQUIRED`, 404 `APPOINTMENT_NOT_FOUND` |
| `GET /billing/status/{patient_id}` | Own bills and total due (INR) | query: `journey_id` | 403 `VERIFICATION_REQUIRED`, 403 `NOT_YOUR_RECORD` |
| `GET /reports/status/{patient_id}` | Report readiness only; results are not stored | query: `journey_id` | 403 `VERIFICATION_REQUIRED`, 403 `NOT_YOUR_RECORD` |
| `POST /consents/notifications` | Record consent to simulated messages, with version and timestamp | `journey_id`, `granted: true`, `version` | 403 `VERIFICATION_REQUIRED`, 423 |
| `POST /notifications/send` | Write to the simulated outbox. Nothing is sent. Text is built by the server | header `Idempotency-Key`; `journey_id`, `appointment_id`, `kind` (`APPOINTMENT_CONFIRMATION` or `POST_VISIT_FOLLOWUP`) | 403 `NOTIFICATION_CONSENT_REQUIRED`, 403 `VERIFICATION_REQUIRED`, 404 `APPOINTMENT_NOT_FOUND`, 422 `IDEMPOTENCY_KEY_REUSED`, 423 |
| `GET /notifications` | Simulated outbox for a journey, each labelled `SIMULATED` | query: `journey_id` | |
| `POST /escalations/handoff` | Create a handoff request, or return the open one at that urgency. Does not connect anyone | `journey_id`, `reason`, `urgency` (`URGENT`/`ROUTINE`), `summary` (max 500, masked) | 404 `JOURNEY_NOT_FOUND` |
| `GET /escalations/{escalation_id}` | Escalation status | | 404 `ESCALATION_NOT_FOUND` |

`reason` values: the red-flag categories (`CHEST_PAIN`, `BREATHING`, `STROKE`, `UNCONSCIOUS`, `SEIZURE`,
`PREGNANCY_BLEEDING`, `HEAVY_BLEEDING`, `ALLERGIC_SWELLING`, `POISONING`, `SELF_HARM`, `HEART_CONCERN`,
`DISTRESS`, `HUMAN_REQUEST`) or `HIS_FAILURE`, `MEDICAL_QUESTION`, `UNKNOWN_QUESTION`, `OTHER`.

Booking and reschedule response (`AppointmentOut`): `appointment_id`, `slot_id`, `doctor_id`, `starts_at`,
`status`, `replayed`. A replay with the same key and body returns the stored result with `replayed: true`.

Escalation response (`EscalationOut`): `escalation_id`, `journey_id`, `reason`, `urgency`, `status`
(`OPEN`, `ACKNOWLEDGED`, `CLOSED`), `summary`, `timed_out` (still OPEN after the 60 s deadline), and
`transfer: "SIMULATED_REQUEST_NOT_CONNECTED"` on every escalation.

## 2. Mock HIS: staff routes, staff token

These need `X-Staff-Token`. The dashboard calls them through the Next.js rewrite.

| Method and path | Purpose | Main error codes |
|---|---|---|
| `POST /api/his/v1/escalations/{id}/acknowledge` | Mark seen. The caller is still not connected | 404 `ESCALATION_NOT_FOUND`, 409 `ESCALATION_CLOSED` |
| `POST /api/his/v1/escalations/{id}/close` | Close. Closing an urgent escalation lets routine actions resume | 404, 409 `ESCALATION_CLOSED` |
| `POST /api/his/v1/appointments/{id}/advance-stage` | Simulated visit: BOOKED -> CHECKED_IN (token) -> COMPLETED. Returns `simulated: true` | 404 `APPOINTMENT_NOT_FOUND`, 409 `VISIT_ALREADY_COMPLETE`, 423 |
| `POST /api/his/v1/admin/fault-inject` | Demo only. Body: `point`, `mode` (`error` or `timeout`, 8 s), `count` (1-20) | 404 `NOT_FOUND` outside demo, 422 `UNKNOWN_FAULT_POINT` |
| `DELETE /api/his/v1/admin/fault-inject` | Clear all faults. 204 | |

Fault points: the endpoint names in `mock_his/faults.py` (for example `appointments.book`) plus
`book.mid_write` and `reschedule.mid_write`. Safety and escalation routes cannot be faulted.

## 3. Call API: `/api/calls`, used by `/call` and the voice worker

`POST /api/calls` needs no token. It returns `call_id`, `call_token`, the greeting, and LiveKit access
(`voice.url`, `voice.token`, valid 10 minutes, one room). Every other route needs `X-Call-Token`;
a wrong or missing token gives 404 `CALL_NOT_FOUND`.

| Method and path | Caller | Purpose |
|---|---|---|
| `POST /api/calls` | Browser | Start a call. Body: `language` (`en` or `hi`) |
| `POST /api/calls/{id}/turn` | Worker | One final transcript. Body: `text`, `heard_reply`. Returns `reply`, `language`, `source` (`SAFETY_RULE`, `RULE`, `AI`), `citations`, `verification_pending`, `end_call`, `spans_ms` |
| `POST /api/calls/{id}/partial` | Worker | Red-flag gate only. Returns `interrupt_speech` |
| `POST /api/calls/{id}/verify` | Browser | OTP from the modal. Body: `code` (6 digits). Never spoken or sent to the LLM |
| `GET /api/calls/{id}/speech` | Worker | Polled. Lines to say unprompted (reply to a typed code, staff updates). Each returned once |
| `GET /api/calls/{id}/state` | Browser | `language`, `verification_pending`, `urgent`, `inbox` |
| `GET /api/calls/{id}/inbox` | Browser | Simulated phone: verification code and outbox messages, all labelled `SIMULATED` |
| `POST /api/calls/{id}/timing` | Worker | Also needs `X-Service-Token`. Stores one voice turn's timings. 204 |
| `POST /api/calls/{id}/end` | Browser, worker | Forget the in-memory session (phone, history). Journey and escalations stay. 204 |

Timing fields: `stt_partial_ms`, `stt_final_ms`, `safety_ms`, `llm_ms`, `tool_ms`, `turn_ms`, `tts_ms`,
`total_ms` (end of speech to sound in the browser), `interrupted`.

## 4. Staff API and dashboard feed

| Method and path | Purpose |
|---|---|
| `GET /api/staff/overview` | Live calls, plus up to 20 calls ended in the last 12 hours (`live`, stage, safety state, language while live, `verified`, `identified`, masked name, appointments), and all escalations not closed, urgent first |
| `GET /api/staff/audit` | Audit rows, newest first. Query: `journey_id`, `event_type`, `before` (row id), `limit` (max 200) |
| `GET /healthz` | Database check, no token |

Both `/api/staff/*` routes need `X-Staff-Token`.

**WebSocket `/ws/staff`.** The first message from the client must be the staff token, within 5 s, so it
never appears in a URL or access log. A wrong token closes the socket with code 4401. Then the server
sends `{"event_type": "CONNECTED"}`, followed by every audit event committed after that point:

```json
{
  "id": 1234,
  "journey_id": "uuid or null",
  "event_type": "ESCALATION_OPENED",
  "actor": "AI | DETERMINISTIC_RULE | HUMAN_STAFF",
  "details": { "escalation_id": "...", "reason": "CHEST_PAIN", "urgency": "URGENT", "simulated": true },
  "created_at": "ISO 8601, UTC"
}
```

- Events are published only after their transaction commits, so rolled-back work never appears.
- `details` contains only allowlisted fields, already masked (`safety/pii_masker.py`, `ALLOWED_FIELDS`).
- A client that falls 500 events behind is unsubscribed and gets no more events. Open question: the server
  does not close that socket, so the dashboard may not notice and reconnect (the code comment assumes it does).
- Event types in code: `JOURNEY_STARTED`, `STAGE_CHANGED`, `SAFETY_HOLD`, `SAFETY_CLARIFY`,
  `SAFETY_CLARIFIED_NEGATIVE`, `ESCALATION_OPENED`, `ESCALATION_REPEATED`, `ESCALATION_ACKNOWLEDGED`,
  `ESCALATION_CLOSED`, `PATIENT_LOOKUP`, `PATIENT_REGISTERED`, `CONSENT_RECORDED`,
  `VERIFICATION_CHALLENGE_SENT`, `VERIFICATION_RESULT`, `CROSS_PATIENT_ACCESS_DENIED`, `ACTION_PROPOSED`,
  `READ_BACK_ANSWERED`, `APPOINTMENT_BOOKED`, `APPOINTMENT_RESCHEDULED`, `VISIT_ADVANCED`,
  `NOTIFICATION_SIMULATED`, `TOOL_CALLED`, `KNOWLEDGE_CITED`, `TURN_COMPLETED`, `VOICE_TURN_TIMED`, `CALL_ENDED`.

## 5. Not built

Spec items with no route in code: staff "redirect" of an escalation (only acknowledge and close exist),
real SMS or WhatsApp delivery, PSTN/SIP. Nothing in the app calls `notifications/send` with
`POST_VISIT_FOLLOWUP` yet; the route accepts it.
