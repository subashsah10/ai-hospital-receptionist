r"""Scores the red-flag gate on eval/safety_phrases.json.

    .\.venv\Scripts\python eval\score_safety.py

"dev" phrases were used to tune the rules, so their score is optimistic.
"sealed" phrases were not read while tuning, but their totals were seen twice.
Do not tune on sealed misses; write a new sealed set instead.
All phrases are model-written. None come from real calls.
"""

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.safety.red_flag_gate import evaluate  # noqa: E402

rows = json.loads((ROOT / "eval" / "safety_phrases.json").read_text(encoding="utf-8"))
for split in ("dev", "sealed"):
    print(split)
    for label in ("red_flag", "negated", "routine"):
        xs = [r for r in rows if r["split"] == split and r["label"] == label]
        c = Counter(evaluate(r["text"]).decision.value for r in xs)
        print(f"  {label:9} n={len(xs):3}  escalate={c['ESCALATE']:3}  clarify={c['CLARIFY']:3}  clear={c['CLEAR']:3}")
