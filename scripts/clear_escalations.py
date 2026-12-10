r"""Closes escalations left by calls that have ended, so the dashboard starts clean.

    .\.venv\Scripts\python scripts\clear_escalations.py          the backend must be running

Calls still in progress are left alone. Each closing is recorded in the audit log as a staff action.
"""

import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.config import get_settings  # noqa: E402

s = get_settings()
with httpx.Client(base_url=s.backend_url, headers={"X-Staff-Token": s.staff_token.get_secret_value()}, timeout=10) as http:
    try:
        seen = http.get("/api/staff/overview").raise_for_status().json()
    except httpx.HTTPError as e:
        sys.exit(rf"The backend did not answer ({type(e).__name__}). Start it with scripts\stack.ps1 first.")
    live = {c["journey_id"] for c in seen["calls"]}
    old = [e for e in seen["escalations"] if e["journey_id"] not in live]
    for e in old:
        http.post(f"/api/his/v1/escalations/{e['escalation_id']}/close").raise_for_status()
    print(f"Closed {len(old)} old escalations. Left {len(seen['escalations']) - len(old)} from calls in progress.")
