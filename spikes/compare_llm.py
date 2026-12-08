r"""Day 0: compare Gemini models with retries off, a hard timeout and minimal thinking.

    .\.venv\Scripts\python spikes\compare_llm.py model-id [model-id ...]
"""

import os
import statistics
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
client = genai.Client(
    api_key=os.environ["GEMINI_API_KEY"],
    http_options=types.HttpOptions(timeout=12000, retry_options=types.HttpRetryOptions(attempts=1)),
)
tool = types.Tool(function_declarations=[types.FunctionDeclaration(
    name="find_slots", description="Find free appointment slots in a department on a day.",
    parameters_json_schema={
        "type": "object", "required": ["department", "day"],
        "properties": {
            "department": {"type": "string", "enum": ["GENERAL_MEDICINE", "CARDIOLOGY", "ORTHOPAEDICS"]},
            "day": {"type": "string", "enum": ["today", "tomorrow", "day_after_tomorrow"]},
        },
    },
)])
SYSTEM = (
    "You are a hospital receptionist. Use the tool to look up slots. "
    "Appointments are always in the future: 'kal' means tomorrow, 'parson' means the day after tomorrow, 'aaj' means today."
)
CASES = [
    ("I need a bone doctor appointment tomorrow", "ORTHOPAEDICS", "tomorrow"),
    ("kal haddi wale doctor ka appointment chahiye", "ORTHOPAEDICS", "tomorrow"),
    ("मुझे कल हड्डी के डॉक्टर का अपॉइंटमेंट चाहिए", "ORTHOPAEDICS", "tomorrow"),
    ("parson dil ke doctor se milna hai", "CARDIOLOGY", "day_after_tomorrow"),
    ("aaj bukhar ke liye doctor milega kya", "GENERAL_MEDICINE", "today"),
]
for model in sys.argv[1:]:
    for level in ("MINIMAL", None):
        cfg = types.GenerateContentConfig(
            system_instruction=SYSTEM, tools=[tool],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=types.ThinkingConfig(thinking_level=level) if level else None,
        )
        times, good, errors, wrong = [], 0, [], []
        for _ in range(3):
            for text, dept, day in CASES:
                t = time.perf_counter()
                try:
                    r = client.models.generate_content(model=model, contents=text, config=cfg)
                except Exception as e:
                    errors.append(f"{type(e).__name__} {getattr(e, 'code', '')} {str(e)[:160]}")
                    if len(errors) >= 2:
                        break
                    continue
                times.append((time.perf_counter() - t) * 1000)
                calls = [(c.name, dict(c.args)) for c in r.function_calls or []]
                if calls == [("find_slots", {"department": dept, "day": day})]:
                    good += 1
                else:
                    wrong.append((text, calls or (r.text or "")[:80]))
            if len(errors) >= 2:
                break
        stats = f"median {statistics.median(times):.0f} ms, max {max(times):.0f} ms" if times else "no successful calls"
        print(f"{model} thinking={level or 'default'}: {good}/{len(times)} correct, {stats}, {len(errors)} errors")
        for w in wrong[:3]:
            print("    wrong:", w)
        for e in errors[:2]:
            print("    error:", e)
