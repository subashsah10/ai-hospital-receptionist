# Working rules

Voice-first hospital receptionist for Code Red '26. Read `PROJECT_SPEC.md` for the contract and `BUILD_PLAN.md` for the current phase and what is blocked.

## Process

- One phase at a time. Stop for team review at each STOP in `BUILD_PLAN.md`.
- Report exact command output, including failures, skips and blocked checks. A stub is never described as working voice.
- One local commit per approved phase. Do not push unless asked.

## Environment

- Windows host, repo at `D:\subash`. C: is nearly full: run `. .\scripts\env.ps1` before any install or run, so caches and temp files stay on D:.
- Use `.\.venv\Scripts\python` (3.13). The machine's default Python is 3.15; do not use it.
- Docker runs only Postgres, Redis and Qdrant. LiveKit (`scripts/livekit.ps1`), FastAPI, the voice worker and Next.js run on Windows.
- Do not put LiveKit back in Docker: it made Docker Desktop's port forwarding hang for every container.
- LiveKit media uses this PC's Wi-Fi address. Restart `scripts/livekit.ps1` after changing network.
- Do not install PyTorch.
- Secrets live in `.env` only. Never print, log or commit them.

```powershell
. .\scripts\env.ps1
docker compose up -d
.\.venv\Scripts\python -m pytest backend\tests -v
```

## Rules that must not break

- `red_flag_gate.py` is deterministic and runs on every transcript chunk, partials included, before any LLM or tool call, and again before a booking commits.
- The LLM may propose a booking but never confirm it. Confirmation is a server-side pending action tied to the exact patient, slot, doctor and time.
- Lock order: journey, then appointment, then slots by ascending ID. Creating an escalation locks the journey too.
- Postgres guarantees slot correctness. Code must be booking-safe with Redis down.
- While an urgent escalation is open, routine mutations are refused. Journey stage is never wiped.
- Mutating booking, reschedule and notification calls require an idempotency key.
- Phone or UHID locates a record; only the OTP verifies. OTPs never enter logs, events, the dashboard or an LLM prompt.
- Everything written to audit, logs or WebSocket goes through the allowlist and `pii_masker.py`.
- `audit_events` is append-only.
- No diagnosis, medication, dosage, treatment or lab interpretation. Prep guidance only from approved documents with a `doc_id`.
- Never claim a transfer or message happened unless it did. Simulated ones are labelled `SIMULATED`.
- Synthetic data only.

## Tests

- Database tests run against real Postgres, not SQLite or mocks, because they check locking.
- Text-run latency is never reported as voice latency.
