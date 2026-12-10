"""Deterministic reading of "the first one" or "10:30 wala", right after the server read out free times.

A match needs the whole utterance and exactly one of the spoken times. Anything else goes to the model.
"""

import re
from datetime import datetime

from app.safety.red_flag_gate import normalise, parse_yes_no

from .scripts import IST

_ORDINAL = {
    word: n
    for n, words in (
        (0, "first 1st pehla pehli pehle pahla pahli पहला पहली पहले फर्स्ट"),
        (1, "second 2nd doosra doosri dusra dusri दूसरा दूसरी दूसरे सेकंड"),
        (2, "third 3rd teesra teesri tisra tisri तीसरा तीसरी तीसरे थर्ड"),
        (-1, "last aakhri akhri आखिरी लास्ट"),
    )
    for word in normalise(words).split()
}
_HOURS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13), strict=True)) | {
    normalise(w): n
    for w, n in {"das": 10, "gyarah": 11, "barah": 12, "chaar": 4, "char": 4, "paanch": 5, "panch": 5, "दस": 10, "ग्यारह": 11, "बारह": 12, "चार": 4, "पांच": 5}.items()
}
_FILL = frozenset(
    normalise(
        "the one ones is fine good ok okay yes please that this time slot option works for me i want would like will take ill "
        "id go with at oclock am pm morning evening afternoon a m p book it wala wali wale theek thik hai haan ji chalega "
        "rahega rahegi sahi baje subah shaam dopahar ko ka kar do dijiye karo mujhe chahiye samay "
        "वाला वाली वाले ठीक है हां जी चलेगा रहेगा सही बजे सुबह शाम दोपहर को का कर दो दीजिए करो मुझे चाहिए समय टाइम बुक"
    ).split()
)
_CLOCK = re.compile(r"(?<!\d)(\d{1,2})(?:\s?[:.]\s?([0-5]\d))?(?!\d)")
_HALF = re.compile(r"(?<![^ ])(?:saadhe|saade|sadhe|साढे) (\S+)")


def pick(text: str, spoken: list[dict]) -> int | None:
    """The slot_id the caller chose, or None."""
    if not spoken:
        return None
    if len(spoken) == 1 and parse_yes_no(text):
        return spoken[0]["slot_id"]
    times = {(int(h) % 12, int(m or 0)) for h, m in _CLOCK.findall(text)}
    rest = [t for t in normalise(_CLOCK.sub(" ", text)).split() if t != "|"]
    words = " ".join(rest)
    if m := _HALF.search(words):
        if m[1] not in _HOURS:
            return None
        times.add((_HOURS[m[1]] % 12, 30))
        rest = _HALF.sub(" ", words).split()
    places = {_ORDINAL[t] for t in rest if t in _ORDINAL}
    rest = [t for t in rest if t not in _ORDINAL]
    for i, t in enumerate(rest):
        # "one" is also part of "the first one", so a spoken hour counts only without an ordinal.
        if t in _HOURS and not places and not (t == "one" and i and rest[i - 1] in ("that", "this", "the")):
            half = i + 1 < len(rest) and rest[i + 1] == "thirty"
            times.add((_HOURS[t] % 12, 30 if half else 0))
            rest[i] = "ok"
            if half:
                rest[i + 1] = "ok"
    if any(t not in _FILL for t in rest) or len(places) + len(times) != 1:
        return None
    if places:
        n = places.pop()
        return spoken[n]["slot_id"] if n < len(spoken) else None
    wanted = times.pop()
    fits = []
    for x in spoken:
        t = datetime.fromisoformat(x["starts_at"]).astimezone(IST)
        if (t.hour % 12, t.minute) == wanted:
            fits.append(x["slot_id"])
    return fits[0] if len(fits) == 1 else None
