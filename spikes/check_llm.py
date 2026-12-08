r"""Day 0: does the Gemini key work, which Flash models can it call, and do tool calls come back valid?

    .\.venv\Scripts\python spikes\check_llm.py [model-id]
"""

import os
import statistics
import sys
import time

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
key = os.getenv("GEMINI_API_KEY")
if not key:
    sys.exit("BLOCKED: GEMINI_API_KEY is empty in .env")

client = genai.Client(api_key=key)
flash = sorted(
    m.name.removeprefix("models/")
    for m in client.models.list()
    if "flash" in m.name and "generateContent" in (m.supported_actions or [])
)
print("Flash models this key lists:", *flash, sep="\n  ")
model = sys.argv[1] if len(sys.argv) > 1 else os.getenv("GEMINI_MODEL")
if not model:
    sys.exit("\nNext: run again with one of these ids, e.g. spikes\\check_llm.py <model-id>")

tool = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="find_slots",
            description="Find free appointment slots in a department on a day.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "department": {"type": "string", "enum": ["GENERAL_MEDICINE", "CARDIOLOGY", "ORTHOPAEDICS"]},
                    "day": {"type": "string", "enum": ["today", "tomorrow"]},
                },
                "required": ["department", "day"],
            },
        )
    ]
)
config = types.GenerateContentConfig(
    system_instruction="You are a hospital receptionist. Use the tool to look up slots.",
    tools=[tool],
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
)
cases = {
    "English": "I need a bone doctor appointment tomorrow",
    "Hinglish": "kal haddi wale doctor ka appointment chahiye",
    "Hindi": "मुझे कल हड्डी के डॉक्टर का अपॉइंटमेंट चाहिए",
}
failed, times = False, []
for label, text in cases.items():
    for _ in range(3):
        t = time.perf_counter()
        r = client.models.generate_content(model=model, contents=text, config=config)
        ms = (time.perf_counter() - t) * 1000
        times.append(ms)
        calls = [(c.name, dict(c.args)) for c in (r.function_calls or [])]
        ok = calls == [("find_slots", {"department": "ORTHOPAEDICS", "day": "tomorrow"})]
        failed |= not ok
        print(f"{'PASS' if ok else 'FAIL'} {label:8} {ms:6.0f} ms  {calls or r.text}")
print(f"\n{model}: median {statistics.median(times):.0f} ms, max {max(times):.0f} ms over {len(times)} calls")
sys.exit(failed)
