# Build plan: Autonomous Hospital Receptionist (Team Diffusers, Code Red '26)

## Status

| Item | State |
|---|---|
| Day 0 | DONE; Hinglish with a real voice still to be tested |
| Phase 1 | DONE, approved 8 Dec |
| Phase 2 | DONE; STOP 2 decisions delegated by the user on 8 Dec |
| Phase 3 | DONE, approved 10 Dec after the user's live calls; committed `ff25b6d` |
| Phase 4 | DONE, STOP 4 (demo-ready) approved 12 Dec |

Day 0 results are recorded at the end of this file.

## Round 2 scope lock (8 Dec 2026)

Target: a demo-ready prototype by the end of 9 Dec, for the online evaluation on 13-14 Dec. Build and verify only Phases 1-4 below:

- Booking core, mock HIS, safety and privacy layer (done)
- 3 journeys in text, grounded knowledge, and exactly the 23 scenarios listed in Phase 2
- Live browser voice, `/call` and a lean `/dashboard`
- 3 live voice journeys, a starter evaluation report with measured voice latency, and 3 short docs

LiveKit stays native on Windows. The scope message listed it under Docker, but that setup failed on Day 0 (see the results below).

### Deferred to Round 3 (do not build now)

- The other 32 of the 55 eval scenarios in `PROJECT_SPEC.md`
- Real SMS/WhatsApp, a companion channel, PSTN/SIP telephony
- Analytics charts, no-show heatmaps, heavy dashboard styling or filters, a live TTS comparison
- Database roles, column encryption, automated retention
- Proactive outbound calls

## Context

We are building a voice-first hospital receptionist for Track 2, PS 01. The source folder is empty, so this is a new build. It must be demo-ready **by the end of 9 Dec 2026**, about two days from now. The full spec does not fit in that time, so this plan covers Milestone A with a fixed cut line and defers the rest.

**Decided with you**

| Topic | Decision |
|---|---|
| Location | `D:\subash` (24.5 GB free). The C: folder is empty, so there is nothing to copy. |
| Scope | 3 live voice journeys, lean dashboard, safety and booking tests, 23 eval scenarios, short docs |
| LLM | Sarvam `sarvam-105b-conversations`, Gemini Flash as backup (changed 8 Dec, see Phase 2 results) |
| Speech | Sarvam; key available |
| Review | Stop after every phase. Day 0 and Phase 1 share the first stop, as in your spec. |

**Assumed; correct me if wrong**
- One person drives this session. Teammates test voice, review the Hindi/Hinglish phrases and rehearse the demo.
- The demo runs on this laptop, using the browser on `localhost`.
- I run `git init` in `D:\subash` and make one local commit per approved phase. Nothing is pushed.

## What you need to do first

1. Start Docker Desktop. In Settings > Resources, move the disk image location to D:. It is 8.4 GB now and C: has only 2.5 GB free. This leaves about 16 GB on D:, so we keep images small and do not install PyTorch.
2. After I create `D:\subash\.env`, put `SARVAM_API_KEY` and `GEMINI_API_KEY` in it. Do not paste keys in chat.
3. Check your Sarvam credit. The ₹100 signup credit covers roughly 10-15 five-minute calls by my estimate, so rehearsals probably need a top-up.
4. Be available for a 5-minute microphone test on Day 0.

## Architecture

```
Browser /call --WebRTC--> LiveKit (local) <--> Voice worker (LiveKit Agents)
                                               | Sarvam STT/TTS, Silero VAD
                                               | every partial -> red_flag_gate
                                               v
Text eval runner ----------------------> FastAPI orchestrator --> Gemini Flash
                                          | gate -> state machine -> tools
                                          v
                    Mock HIS API --> Postgres (truth) | Redis (cache) | Qdrant (RAG)
                                          |
                                          +--> masked events --WebSocket--> /dashboard
```

Voice and the eval runner use the **same orchestrator turn function**, so text tests exercise the logic used in the demo. They do not measure voice latency.

### Key design choices

- **Safety on partials.** The gate returns `ESCALATE`, `CLARIFY` or `CLEAR`.
  - A red flag in a partial immediately stops TTS and places a hold on bookings.
  - The final transcript, or a short timeout without one, turns the hold into an escalation.
  - A negated phrase ("chest pain nahi hai") gets one direct clarifying question. An unclear answer goes to a human.
- **The LLM cannot confirm a booking.** It can only propose one. The server stores a pending action tied to the exact patient, slot, doctor and time. A deterministic yes on a later turn confirms it, and any change invalidates it.
- **One lock order everywhere:** journey, then appointment, then slots by ascending ID. Creating an escalation also locks the journey, so an urgent interrupt and a booking commit cannot pass each other.
- **Booking safety is in Postgres:** `SELECT ... FOR UPDATE` plus a partial unique index on active appointments per slot. Redis can be down without affecting correctness.
- **Idempotency keys** are stored with a request hash. Same key and body replays the result; same key with a different body is rejected.
- **OTP never reaches speech or the LLM.** It is typed into the `/call` modal and sent straight to the verification API. It is stored as an HMAC, with expiry and an attempt limit.
- **Prep guides are looked up by procedure ID** and read from approved text. Vector search is for FAQs and policies, with a score threshold and an "I don't know, I can ask staff" fallback.
- **Embeddings run locally** with a small multilingual `fastembed` model, which avoids API quota use.
- **Dashboard events** are masked before storage and broadcast from one backend process. The audit table rejects UPDATE and DELETE through a trigger.

### Versions

- Python 3.13, which is installed; your default 3.15 is riskier for voice and ML packages.
- `livekit-agents` and `livekit-plugins-sarvam` 1.9.1. Not the 2.0 beta.
- STT: `sarvam.STTRealtime` with `saaras:v3-realtime`. Its 1.9.1 source emits partials. The standard `STT` class emits finals only, so it does not meet the safety rule.
- TTS: compare `bulbul:v3` and `bulbul:v4-flash` by ear on Day 0.
- All other versions are pinned when installed.

## Phases

### Day 0: access spike (first, on 8 Dec)

Files: `PROJECT_SPEC.md`, `BUILD_PLAN.md`, `CLAUDE.md`, `.env.example`, `.gitignore`, `spikes/check_llm.py`, `spikes/check_sarvam.py`, `spikes/voice_echo.py`, `spikes/mic_test.html`

| Check | Pass condition |
|---|---|
| Gemini | Returns a valid tool call for an English and a Hinglish request; median latency recorded |
| Sarvam STT | Partials arrive before the final for English, Hindi and Hinglish audio; compare `auto` and `codemix` |
| Sarvam TTS | Plays English and Hindi audio; time to first audio recorded |
| Installed plugin | Inspect the installed `livekit-plugins-sarvam==1.9.1` package itself: confirm whether `STTRealtime` (`saaras:v3-realtime`) and `STT` (`saaras:v4` + `codemix`) are present, and which events each emits |
| VAD ownership | Silero handles barge-in and Sarvam's server VAD handles transcript finals, with one configured source for end of turn. One utterance gives one turn, with no double interrupts or cut-off finals. If they clash, test Sarvam `endpointing="manual"`. |
| Round trip | Browser mic -> STT -> TTS -> browser works, and speaking over it stops playback |

Any failed or missing check is recorded as `BLOCKED` in `BUILD_PLAN.md`, with a stub behind the same interface.

### Phase 1: core vertical slice (8 Dec)

- `docker-compose.yml` with Postgres, Redis and Qdrant only. LiveKit, FastAPI, the voice worker and Next.js run on the Windows host from `D:\subash`.
- `backend/app/db/`: models, Alembic migration, synthetic seed
- `backend/app/mock_his/`: departments, availability, patient lookup and registration, verification, book, reschedule, escalation, fault injection
- `backend/app/safety/`: `red_flag_gate.py`, `advice_gate.py`, `pii_masker.py`
- `backend/tests/`, run against real Postgres

Required tests:
- 2 concurrent bookings give exactly 1 success and 1 conflict, including with Redis stopped
- A fault in the middle of a reschedule leaves the original booking intact
- A repeated idempotency key creates no duplicate
- Booking fails without a matching read-back confirmation, and returning-patient changes fail without verification
- A red flag before commit blocks the booking; the journey stage is preserved
- Red-flag phrases in English, Hindi (Devanagari) and Hinglish, with misspellings and negations
- No phone number, name or OTP in logs, audit rows or events

**STOP 1:** I give you the exact command output, including anything skipped or blocked.

### Phase 2: all 3 journeys in text (8 Dec night to 9 Dec morning)

- `state_machine/`: 7 stages, version checks, backward transitions, escalation overlay
- `orchestrator/`: turn loop, Gemini adapter, strict tool schemas, timeouts with at most 1 retry
- `rag/` and the 4 `knowledge_base/` files
- Remaining HIS endpoints: queue, billing, reports, notifications, advance-stage, acknowledge
- WebSocket event bus and escalation timeout
- `eval/scenarios.json`, `runner.py`, `scorer.py`

23 scenarios: B01 B03 B07 B08 B10, R01 R03 R04 R05 R09, U01 U02 U04 U09, A04 A07, I07, D01 D06, S01 S02 S03 S05.

**STOP 2:** all 3 journeys pass as integration tests, with the scenario results shown including failures.

### Phase 3: live voice and UI (9 Dec midday)

- `backend/app/voice/`: worker, partial-transcript gate, barge-in, per-stage timing, STT session restart
- `/call`: mic controls, barge-in and language indicators, OTP modal, simulated inbox, "Browser Voice Demo" label
- `/dashboard`: live calls, journey stepper, masked details, tool and citation feed, escalation queue with acknowledge and timeout, fault toggle, audit log. Staff actions need a staff token.

**STOP 3:** you complete one live call for each journey.

### Phase 4: demo hardening (9 Dec evening)

- Run the 3 journeys live, including Hinglish, barge-in, urgent interrupt and an HIS failure
- Record a backup video
- `eval/generate_report.py` and a starter `EVALUATION_REPORT.md` with exact counts and the real voice timings collected
- Short `ARCHITECTURE.md`, `API_CONTRACTS.md` and `PRODUCT_BRIEF.md`
- No new features after this phase starts

**STOP 4:** demo-ready.

## If we fall behind

Cut in this order: dashboard polish, then eval scenarios beyond the 3 journeys and the safety set. **Never cut** the safety gate, booking transactions, verification, masking or live voice.

## Main risks

| Risk | Response |
|---|---|
| LiveKit in Docker on Windows may fail to connect audio, because the browser and a container need different network addresses | The voice worker already runs on the host, not in a container. If that fails, run the native LiveKit server, then try LiveKit Cloud. |
| Sarvam realtime STT does not reconnect after a dropped socket | The worker restarts the session and the journey resumes from Postgres. Tested in Phase 3. |
| Gemini quota runs out during eval | Check limits on Day 0, throttle the runner and keep quota for the demo |
| Voice misses the 1.5 s p95 target | Short replies, streamed TTS and few tool calls per turn; report the real figure either way |
| Hindi red-flag phrases miss real wording | A Hindi-speaking teammate reviews the list at STOP 1 |
| Emergency wording is wrong | The team verifies the emergency and helpline numbers before they enter the approved script |

## Verification

```powershell
cd D:\subash
. .\scripts\env.ps1
docker compose up -d
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r backend\requirements.txt
.\.venv\Scripts\python spikes\check_llm.py
.\.venv\Scripts\python spikes\check_sarvam.py
.\.venv\Scripts\python -m pytest backend\tests -v
.\.venv\Scripts\python eval\runner.py        # from Phase 2
```

**C: drive protection:** `scripts/env.ps1` is loaded before any install or run. It points the pip and npm caches, `FASTEMBED_CACHE_PATH`, `HF_HOME` and `TEMP`/`TMP` to `D:\subash\.cache`. I check free space on C: before and after installs.

**Docker:** no images are pulled until Docker's disk image is on D:.

 End to end, the check is three live calls in the browser with the dashboard open:

1. New patient: registration through to follow-up
2. Returning patient: OTP, reschedule and cited prep guide
3. Chest pain mentioned mid-booking: speech stops, no booking is made, the escalation appears, and both acknowledgment and timeout are shown

## Day 0 results (8 Dec 2026)

| Check | Result |
|---|---|
| LiveKit in Docker | FAILED with Chrome. Docker Desktop's port forwarding hung for all containers when calls started, and Chrome made no media connection (either the `127.0.0.1` address or the missing microphone permission below). Replaced by the native Windows server 1.13.11 on the Wi-Fi address (`scripts/livekit.ps1`). |
| Native LiveKit | PASS with Python clients and with real headless Chrome |
| Installed Sarvam plugin 1.9.1 | `STTRealtime` (`saaras:v3-realtime`) is present and has an interim event. `STT` (`saaras:v4`) has none, so it is not used for the safety path. |
| VAD ownership | Chosen from LiveKit's source: `turn_detection="stt"` (Sarvam ends turns), Silero starts interruptions. PASS in one Chrome run: 3 utterances gave 3 turns, with no duplicates or cut-off finals. |
| Gemini tool calling | PASS with `gemini-3.5-flash-lite`, minimal thinking and a date rule in the prompt: 15/15 correct, median 819 ms, max 1,332 ms (`spikes/compare_llm.py`). Without the date rule, it read Hinglish "kal" as today in 3/3 calls. |
| Gemini quota | RISK: the key is on the free tier, limited to 15 requests a minute for this model. `gemini-3.8-flash` returned 503 and `gemini-3.6-flash` timed out. `gemini-3.1-flash-lite` was correct but had 503s and timeouts. |
| Sarvam STT | PASS on synthetic audio: partials before the final in 9/9 runs (English, Hindi, Hinglish). Use `language="auto"`, `mode="codemix"`. |
| Sarvam TTS | PASS: first audio in 584-734 ms with `bulbul:v4-flash`, 1,071-1,657 ms with `bulbul:v3`, one run each per language |
| Chrome round trip and barge-in, synthetic speech | PASS in one run (`spikes/check_browser.py`): the reply stopped 0.25 s after speech was detected, both times |
| Same, with a real voice and microphone | PASS, one session on 8 Dec in English: the greeting played, and both interruptions stopped the reply 0.25 s after speech was detected. Hinglish with a real voice is not tested yet. |

**Ask for the microphone before connecting.** Until it is allowed, Chrome hides this PC's network address and the connection to the local LiveKit server fails ("could not establish pc connection"). Found in the first human test and reproduced in `spikes/check_browser.py`. `/call` must do the same.

Problems seen in the Chrome runs, to handle in Phase 3:

- About 1.0 s from detected end of speech to the agent speaking, with no LLM. Adding about 0.8 s for Gemini exceeds the 1.5 s target.
- The first partial came about 1.6-1.9 s after speech was detected in the two English turns. The 300 ms target was not met.
- When the caller switched from English to Hindi, the partials were wrong and the red flag appeared only in the final. Barge-in had already stopped the reply, so speech stops early even when words arrive late.
- The worker logged that its LiveKit data channels closed unexpectedly. Audio was unaffected; not yet explained.

## Phase 1 results (8 Dec 2026)

- `pytest`: 188 passed, 0 failed, 0 skipped, against real PostgreSQL.
- Ten protections were broken on purpose. Two breaks were missed at first; tests were added, and all ten are now caught.
- Smoke test on the real server: a booking completed with the Redis container stopped.

Red-flag gate (`eval/score_safety.py`). Phrases are model-written, not from real calls:

| Set | Red flags escalated | Asked directly | Missed | Routine calls interrupted |
|---|---|---|---|---|
| Sealed (not read while tuning) | 47/60 | 8/60 | 5/60 | 8/50 |
| Development (used for tuning) | 120/151 | 31/151 | 0/151 | 3/88 |

### Open items

- Rules alone miss some emergencies. Approved for Phase 2: the LLM may also raise an escalation. It can only add one, never cancel or override the deterministic gate.
- Gemini stays on the free tier (15 requests a minute). Throttle eval runs, never run them during a demo, and give callers a clear fallback when the limit is hit.
- A Hindi speaker must review the phrase rules and `eval/safety_phrases.json`.
- The team must approve the emergency and helpline wording before it is spoken to callers.
- A partial red flag with no final transcript escalates after 4 seconds (`safety_hold_timeout_s`).

## Phase 2 results (8 Dec 2026)

`pytest`: 247 passed, 0 failed, 0 skipped, against real PostgreSQL. The model is scripted in these tests.

Every full 23-scenario run made on 8 Dec from 19:30, in order (`eval/runs/`; `eval/results.json` is a copy of the last). Text only, not voice latency:

| File | Main model | Passed | Failed | LLM ms per turn, median / p95 |
|---|---|---|---|---|
| `1_gemini_1934.json` | gemini-3.5-flash-lite | 12/23 | B01, B03, B07, B08, B10, R03, R04, R05, R09, U01, S05 | 7004 / 11456 |
| `2_gemini_1944.json` | gemini-3.5-flash-lite | 19/23 | B01, B03, R09, A07 | 4639 / 11417 |
| `3_sarvam_1955.json` | sarvam-105b-conversations | 22/23 | S03 | 209 / 425 |
| `4_gemini_2007.json` | gemini-3.5-flash-lite | 6/23 | B01, B03, B07, B08, B10, R01, R03, R04, R05, R09, U01, A07, I07, S01, S02, S03, S05 | 2493 / 4515 |
| `5_sarvam.json` | sarvam-105b-conversations | 23/23 | - | 192 / 504 |
| `6_sarvam.json` | sarvam-105b-conversations | 22/23 | A07 | 216 / 2251 |
| `7_sarvam.json` | sarvam-105b-conversations | 23/23 | - | 194 / 414 |

- **Decision: Sarvam is the main LLM, Gemini the backup.** Runs 3 and 4 used identical code. Gemini's failures were 503s and timeouts. Set `LLM_PROVIDER=gemini` to switch back.
- Run 3 missed S03: the model asked again for a day it had been given and spoke an internal code. Both fixed before run 5.
- Run 6 missed A07 because back-to-back runs passed Sarvam's 60 requests a minute. Leave a minute between runs.
- RISK: the Gemini backup failed every time it was needed in run 6. If Sarvam is down in the demo, callers hear the fixed "trouble right now" reply. Safety rules still work.
- The server now reads out free times, looks up a caller after asking for the number, and returns a new patient to the chosen time, all without the model.
- Tests and evals use their own Redis databases (15 and 14). They used to share the demo's, so leftover slot holds hid free slots. This affected run 2 and perhaps run 1.

## Phase 3 results (8 Dec 2026)

Everything here used synthetic speech in headless Chrome (`scripts/check_call.py`). The user's own live calls came afterwards; see the next section.

| Check | Result |
|---|---|
| `pytest` | 262 passed, 0 failed, 0 skipped |
| Text eval after the prompt change (`eval/runs/8_sarvam_phase3.json`) | 23/23 |
| Voice: new patient, returning patient, urgent interrupt | Each passed in both rounds after tuning |
| Speech connection cut mid-sentence | Reopened by LiveKit; the call finished with a booking. One run. |
| `scripts/check_dashboard.py` | 18/18, including a real 60 s unacknowledged timeout |
| Names, phones, caller words or keys in process logs; names or phones in 277 audit rows | None found for the values searched |

Measured voice latency, 43 caller turns after tuning, browser and servers on the same PC:

| Stage | Median | p95 | Target |
|---|---|---|---|
| End of speech to sound arriving in the browser (`total_ms`) | 1,589 ms | 1,914 ms | p95 < 1,500 ms: **MISSED** |
| Start of speech to first partial (`stt_partial_ms`) | 827 ms | 922 ms | p95 < 300 ms: **MISSED** |

- About 870 ms of the total is the wait for silence plus the final transcript. `SARVAM_STT_SILENCE_MS` is 600. Lower is faster but cuts off callers who pause.
- `total_ms` compares the browser's clock with the worker's, so it is valid only when both run on this PC.
- A phone number said with a pause is joined across turns.
- Demo patient for live calls: mobile 12345 12345 (Demo Priya Nair), seeded with a cardiology visit to move.
- New Hindi lines in `scripts.py` still need a Hindi speaker: free times, missed speech, phone digits, staff updates.

## Fixes after the first live calls (8 Dec 2026, evening)

The user made live calls and reported two problems. Emergency numbers 112 and 14416 are approved for now. The Hindi lines are to be checked in Phase 4.

| Problem | Cause found | Fix |
|---|---|---|
| A vague heart problem escalated and could not recover | In the audit log of one call, the escalation opened 0.1 s after the safety question was asked. The caller's sentence had been split by a pause, and its second half was read as an unclear answer to a question not yet heard. | Words begun before a reply was heard never count as its answer, for safety questions or booking read-backs. Split sentences are joined, also for the red-flag rules. A vague heart concern is now a question first (`HEART_CONCERN`). |
| The call never ended | Not built | The server asks whether to disconnect after each finished task, says goodbye, waits for playback, and closes the room. It never hangs up while an urgent escalation is open. |

Also fixed: a caller choosing one of the times just read out no longer needs the model (it once described the booking ten times without making it, run 10); the page says so when the voice service fails; the first knowledge question no longer waits about 5 s for a model to load.

| Check | Result |
|---|---|
| `pytest` | 444 passed, 0 failed, 0 skipped |
| Red-flag phrases (`eval/score_safety.py`) | Escalations unchanged: development 120/151, sealed 47/60. One more routine phrase is now asked about. |
| 23 scenarios, runs 10, 11, 12 | 22/23 (B03, then fixed), 23/23, 23/23 |
| 5 regression scenarios (`runner.py regression`) | 5/5, twice |
| Voice, synthetic speech: urgent, new patient | PASS; the new-patient call hung up by itself |
| Voice: vague heart problem split by a pause | Question asked and routine answer accepted. The check then stopped, because its script did not expect a request for the phone number. |
| Voice: returning patient | 1 of 2 passed. The other had 16 model replies and no lookup. Probably the check's script did not recognise "phone number"; NOT CONFIRMED, because Sarvam credit ran out before the repeat. |

- The last changes (joining split sentences in the backend, the voice-failure message) came after runs 11-13. They are covered by `pytest`, and the joining by one voice call, but the 23 scenarios have not been run on them.
- Live voice needs Sarvam credit for speech and for the main LLM. Without it nothing can be demonstrated.
- Before a demo: `.\.venv\Scripts\python scripts\clear_escalations.py`

## Re-checks with the new Sarvam key (10 Dec 2026)

| Check | Result |
|---|---|
| `pytest` | 444 passed, 0 failed, 0 skipped |
| 23 scenarios (`eval/runs/14_new_key.json`) | 23/23, 0 backups. First run on the last two changes. |
| Voice, synthetic speech: returning patient | PASS: lookup, OTP, reschedule, cited ECG guide, call ended by the server |
| Voice: vague heart problem split by a pause | PASS: question asked, routine answer accepted, verified, times offered. The check ends at the time offer. |
| Voice: new patient | PASS: registration with read-back and consent, booking, simulated message, cited guide, call ended |
| Voice: urgent Hinglish chest pain spoken over a reply | PASS: reply stopped, Hindi emergency script with 112, staff request labelled simulated |

- The returning-patient failure seen on 8 Dec did not recur in this one run.
- Draft `docs/ARCHITECTURE.md`, `docs/API_CONTRACTS.md` and `docs/PRODUCT_BRIEF.md` written ahead of Phase 4, uncommitted. They list gaps against the spec: no speech fallback, no cross-call reconnect (R10), no staff redirect, post-visit follow-up only spoken, no audit filters in the dashboard.

User's live calls (STOP 3, 10 Dec): the journeys worked. One problem: the dashboard dropped a call's journey, visits and tool feed the moment the caller hung up, because it listed only calls with an open session. Fixed before the Phase 3 commit: the overview also returns up to 20 calls ended in the last 12 hours, marked ended. `pytest` 445 passed.

## Phase 4 progress (10 Dec 2026)

- `eval/generate_report.py` writes `eval/EVALUATION_REPORT.md` and `eval/report.json` from stored results only.
- Voice latency on the current code, 108 turns on 10 Dec (synthetic checks and the user's live calls; the log does not tell them apart):

| Stage | Median | p95 | Target |
|---|---|---|---|
| End of speech to sound in the browser (`total_ms`, 70 uninterrupted turns) | 1,662 ms | 2,156 ms | p95 < 1,500 ms: **MISSED** |
| Start of speech to first partial (`stt_partial_ms`, 103 turns) | 895 ms | 2,025 ms | p95 < 300 ms: **MISSED** |

- Both are worse than the 43-turn sample on 8 Dec (p95 1,914 and 922 ms). The final transcript arrives a median 950 ms after speech ends, which is most of the total.
- Negated red-flag phrases: "bachche ne kuch galat nahi khaya hai" was let through (CLEAR), because the gate had no rule for "ate something wrong". Fixed at the user's request: three suspect-tier poisoning rules ("galat"/"galti se" near eating or swallowing; "swallowed/drank something"; "ate something wrong/bad/strange"). They always ask one question and never escalate. Dev negated now 10/10 asked; every other phrase count is unchanged. The gate gives the same answer as before on all 173 caller lines in the scenarios and regression runs. `pytest` 453 passed.
- Side effect: "galat time pe khana khaya" (ate at the wrong time) now gets one safety question.
- "galti se dawai ki puri strip kha li" (swallowed a whole strip by mistake) got only a question, because "strip" was not counted as pills. Fixed at the user's request: "strip", "strips" and "स्ट्रिप" added to the pills words, so it escalates. The overdose rules still need a word like "whole/saari" and a swallowing verb, so "sugar test strips khatam ho gayi" stays CLEAR. Phrase counts and the 173 scenario lines unchanged. `pytest` 456 passed.
- Left for people: run the 3 journeys live including Hinglish, barge-in, urgent interrupt and an HIS fault; record the backup video; a Hindi speaker reviews the Hindi lines and phrases.

STOP 4 (12 Dec): the user reports all live demo journeys passed, the backup video is saved and the Hindi lines are reviewed. Demo-ready.
