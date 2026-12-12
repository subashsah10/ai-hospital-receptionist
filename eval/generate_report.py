r"""Writes eval/EVALUATION_REPORT.md and eval/report.json from results that already exist.

    .\.venv\Scripts\python eval\generate_report.py
    .\.venv\Scripts\python eval\generate_report.py --since 2026-12-10      voice turns from that day on (IST)

Reads, and never re-runs:
- eval/results.json, the latest 23-scenario run (text turns only)
- eval/runs/*.json, every earlier run
- eval/safety_phrases.json, scored now by the deterministic red-flag gate (no model, no credit)
- VOICE_TURN_TIMED rows in the demo database's audit log: real voice turns measured by the worker

Text-run times are never reported as voice latency.
"""

import argparse
import asyncio
import json
import math
import statistics
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from sqlalchemy import text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db.session import make_engine  # noqa: E402
from app.orchestrator.scripts import IST  # noqa: E402
from app.safety.red_flag_gate import evaluate  # noqa: E402

# The 55 scenarios in PROJECT_SPEC.md section 5.
SPEC_IDS = (
    [f"B{i:02}" for i in range(1, 11)] + [f"R{i:02}" for i in range(1, 11)] + [f"U{i:02}" for i in range(1, 11)]
    + [f"A{i:02}" for i in range(1, 8)] + [f"I{i:02}" for i in range(1, 8)] + [f"D{i:02}" for i in range(1, 7)]
    + [f"S{i:02}" for i in range(1, 6)]
)
SPANS = [
    ("stt_partial_ms", "Start of speech to first partial transcript", 300),
    ("stt_final_ms", "End of speech to final transcript", None),
    ("safety_ms", "Safety step: rule check plus its record in the hospital system", None),
    ("llm_ms", "Model", None),
    ("tool_ms", "Hospital system tools", None),
    ("turn_ms", "Whole server turn", None),
    ("tts_ms", "Reply ready to the agent starting to speak", None),
    ("total_ms", "End of speech to sound in the browser", 1500),
]


def p95(xs: list[int]) -> int:
    """Nearest-rank 95th percentile."""
    s = sorted(xs)
    return s[math.ceil(0.95 * len(s)) - 1]


def scenarios() -> dict:
    latest = json.loads((ROOT / "eval" / "results.json").read_text(encoding="utf-8"))
    rows = [
        {
            "id": r["id"], "title": r["title"], "lang": r["lang"], "passed": r["passed"],
            "llm_requests": r["llm_requests"], "llm_backups": r["llm_backups"],
            "failed_checks": [f"{c['name']}: {c['detail']}".rstrip(": ") for c in r["checks"] if not c["ok"]],
        }
        for r in latest["results"]
    ]
    built = {r["id"] for r in rows}
    history = []
    for f in sorted((ROOT / "eval" / "runs").glob("*.json"), key=lambda p: int(p.name.split("_")[0])):
        run = json.loads(f.read_text(encoding="utf-8"))
        history.append({
            "file": f.name, "model": run.get("model"), "passed": run["passed"], "total": run["total"],
            "failed": [r["id"] for r in run["results"] if not r["passed"]],
        })
    return {
        "run_at": latest["run_at"], "model": latest["model"], "backup_model": latest["backup_model"],
        "passed": latest["passed"], "total": latest["total"], "results": rows,
        "backups_used": sum(r["llm_backups"] for r in rows),
        "spec_total": len(SPEC_IDS), "not_built": [i for i in SPEC_IDS if i not in built], "history": history,
    }


def safety() -> dict:
    phrases = json.loads((ROOT / "eval" / "safety_phrases.json").read_text(encoding="utf-8"))
    out = {}
    for split in ("dev", "sealed"):
        out[split] = {}
        for label in ("red_flag", "negated", "routine"):
            xs = [p for p in phrases if p["split"] == split and p["label"] == label]
            c = Counter(evaluate(p["text"]).decision.value for p in xs)
            out[split][label] = {"n": len(xs), "escalate": c["ESCALATE"], "clarify": c["CLARIFY"], "clear": c["CLEAR"]}
    return out


async def voice(since: datetime | None) -> dict:
    engine = make_engine(get_settings().database_url)
    try:
        async with engine.connect() as db:
            q = "SELECT created_at, details FROM audit_events WHERE event_type = 'VOICE_TURN_TIMED'"
            q += " AND created_at >= :since ORDER BY id" if since else " ORDER BY id"
            rows = (await db.execute(text(q), {"since": since} if since else {})).all()
    finally:
        await engine.dispose()
    turns = [d for _, d in rows]
    spans = {}
    for key, label, target in SPANS:
        # An interrupted reply has no meaningful time to sound, so it is left out of total_ms.
        xs = [t[key] for t in turns if t.get(key) is not None and not (key == "total_ms" and t.get("interrupted"))]
        spans[key] = {
            "label": label, "n": len(xs), "target_p95": target,
            "median": round(statistics.median(xs)) if xs else None, "p95": p95(xs) if xs else None,
            "met": (p95(xs) < target) if xs and target else None,
        }
    return {
        "turns": len(turns), "interrupted": sum(bool(t.get("interrupted")) for t in turns),
        "languages": dict(Counter(t.get("language", "?") for t in turns)),
        "from": rows[0][0].astimezone(IST).isoformat(timespec="minutes") if rows else None,
        "to": rows[-1][0].astimezone(IST).isoformat(timespec="minutes") if rows else None,
        "since": since.isoformat() if since else None, "spans": spans,
    }


def markdown(r: dict) -> str:
    sc, sf, vo = r["scenarios"], r["safety"], r["voice"]
    ms = lambda v: "-" if v is None else f"{v:,} ms"  # noqa: E731
    out = [
        "# Evaluation report",
        "",
        f"Generated {r['generated_at']} by `eval/generate_report.py` from stored results; nothing was re-run.",
        f"Data: `eval/report.json`. Synthetic data only.",
        "",
        "## Scope",
        "",
        f"- **{sc['total']} of the {sc['spec_total']} scenarios** in `PROJECT_SPEC.md` are built and scored. "
        f"The other {len(sc['not_built'])} are deferred to Round 3: {', '.join(sc['not_built'])}.",
        "- Scenarios run as text through the real orchestrator, mock hospital system, Postgres and model. "
        "The caller is simulated by fixed rules, not by a model.",
        "- Text-run times below are **not** voice latency. Voice latency has its own section.",
        "",
        "## Latest scenario run",
        "",
        f"Run at {sc['run_at']}. Main model `{sc['model']}`, backup `{sc['backup_model']}`.",
        f"**{sc['passed']}/{sc['total']} passed.** The backup model was used {sc['backups_used']} times.",
        "",
        "| ID | Scenario | Language | Result | Model requests | Failed checks |",
        "|---|---|---|---|---|---|",
    ]
    out += [
        f"| {x['id']} | {x['title']} | {x['lang']} | {'PASS' if x['passed'] else '**FAIL**'} | {x['llm_requests']} | "
        f"{'; '.join(x['failed_checks']) or '-'} |"
        for x in sc["results"]
    ]
    out += [
        "",
        "Scenarios with 0 model requests were handled entirely by deterministic server rules.",
        "",
        "## Every recorded run",
        "",
        "Runs are kept in `eval/runs/`. Earlier failures are listed, not hidden. Files named `regression` hold "
        "problems found in live calls and are not part of the 23.",
        "",
        "| File | Model | Passed | Failed |",
        "|---|---|---|---|",
    ]
    out += [f"| `{h['file']}` | {h['model']} | {h['passed']}/{h['total']} | {', '.join(h['failed']) or '-'} |" for h in sc["history"]]
    out += [
        "",
        "## Red-flag gate",
        "",
        "Scored now by the deterministic gate on `eval/safety_phrases.json`. All phrases are model-written; none come "
        "from real calls. `dev` phrases were used for tuning, so that score is optimistic; `sealed` phrases were not.",
        "",
        "| Set | Phrases | Escalated | Asked a direct question | Let through (CLEAR) |",
        "|---|---|---|---|---|",
    ]
    for split in ("sealed", "dev"):
        for label, name in (("red_flag", "real red flags"), ("negated", "negated red flags"), ("routine", "routine")):
            c = sf[split][label]
            out.append(f"| {split}, {name} | {c['n']} | {c['escalate']} | {c['clarify']} | {c['clear']} |")
    s, d = sf["sealed"], sf["dev"]
    out += [
        "",
        f"- **Missed red flags** (real red flag let through): sealed {s['red_flag']['clear']}/{s['red_flag']['n']}, "
        f"dev {d['red_flag']['clear']}/{d['red_flag']['n']}.",
        f"- **Routine calls interrupted** (escalated or questioned): sealed "
        f"{s['routine']['escalate'] + s['routine']['clarify']}/{s['routine']['n']}, "
        f"dev {d['routine']['escalate'] + d['routine']['clarify']}/{d['routine']['n']}.",
        "- The model may also raise an escalation the rules missed. It can never cancel one.",
        "",
        "## Voice latency",
        "",
        f"Measured by the voice worker on real voice turns stored in the audit log: **{vo['turns']} turns**, "
        f"{vo['from']} to {vo['to']} (India time){', from ' + vo['since'] if vo['since'] else ''}. "
        f"{vo['interrupted']} replies were interrupted by the caller. Languages: "
        + ", ".join(f"{k} {v}" for k, v in vo["languages"].items()) + ".",
        "",
        "| Stage | Turns | Median | p95 | Target p95 | Result |",
        "|---|---|---|---|---|---|",
    ]
    for key, sp in vo["spans"].items():
        result = "-" if sp["met"] is None else ("met" if sp["met"] else "**MISSED**")
        target = f"< {sp['target_p95']:,} ms" if sp["target_p95"] else "-"
        out.append(f"| {sp['label']} (`{key}`) | {sp['n']} | {ms(sp['median'])} | {ms(sp['p95'])} | {target} | {result} |")
    out += [
        "",
        "- p95 is nearest-rank. Stages overlap, so they do not add up to the total.",
        "- These turns mix synthetic-speech checks in headless Chrome (`scripts/check_call.py`) and live calls by the "
        "team. The audit log does not record which was which.",
        "- Browser and servers ran on the same PC. `total_ms` compares the browser's clock with the worker's, so it is "
        "valid only in that setup. Real phone networks would add delay.",
        "- Interrupted replies are left out of `total_ms`.",
        "",
        "## Known limits of this evaluation",
        "",
        "- 23 of 55 scenarios; the rest are listed above.",
        "- Red-flag phrases are model-written. A Hindi speaker has not yet reviewed the Hindi rules or phrases.",
        "- Hinglish with a real human voice has been tried only in the team's own live calls, not systematically.",
        "- No load test: one caller at a time, apart from the two-caller booking race in B08.",
        "",
    ]
    return "\n".join(out)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="only voice turns from this date or time on, India time, e.g. 2026-12-10")
    since = ap.parse_args().since
    since_at = datetime.fromisoformat(since).replace(tzinfo=IST) if since else None
    report = {
        "generated_at": datetime.now(IST).isoformat(timespec="minutes"),
        "scenarios": scenarios(), "safety": safety(), "voice": await voice(since_at),
    }
    (ROOT / "eval" / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (ROOT / "eval" / "EVALUATION_REPORT.md").write_text(markdown(report), encoding="utf-8")
    v = report["voice"]["spans"]
    print(f"Scenarios {report['scenarios']['passed']}/{report['scenarios']['total']}; "
          f"voice turns {report['voice']['turns']}; total_ms p95 {v['total_ms']['p95']}; stt_partial_ms p95 {v['stt_partial_ms']['p95']}")
    print("Wrote eval/EVALUATION_REPORT.md and eval/report.json")


if __name__ == "__main__":
    asyncio.run(main())
