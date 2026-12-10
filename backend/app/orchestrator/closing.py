"""Deterministic reading of "I am done" and "hang up", in English, Hindi and Hinglish.

A match needs the whole utterance: "bye" ends a call, "before I say bye, what is my bill" does not.
"""

import re
from enum import StrEnum

from app.safety.red_flag_gate import normalise


class Wish(StrEnum):
    END = "END"  # asks to hang up, or says bye
    DONE = "DONE"  # needs nothing more
    THANKS = "THANKS"  # only thanks


def _phrases(items: str) -> str:
    return "|".join(sorted((re.escape(normalise(x)) for x in items.strip().split("\n")), key=len, reverse=True))


_DO = r"(?: (?:kar|kr|कर))?(?: (?:do|dijiye|dijiyega|dena|den|de|dein|sakte|sakti|दो|दीजिए|दीजिएगा|देना|दें|दे|सकते|सकती)){0,2}(?: (?:hain|hai|ho|हैं|है|हो))?"
_HANG = "(?:disconnect|kaat|kat|kaato|kato|cut|rakh|rakho|band|डिस्कनेक्ट|काट|काटो|कट|रख|रखो|बंद)"
_LINE = "(?:call|phone|line|कॉल|फोन|लाइन)"
_END = re.compile(
    r"(?<![^ ])(?:"
    + _phrases("""good bye
goodbye
bye bye
bye
hang up
end the call
end call
end this call
disconnect the call
disconnect this call
cut the call
cut the phone
alvida
अलविदा
बाय बाय
बाय
गुड बाय
गुडबाय
rakhta hoon
rakhti hoon
rakhta hu
rakhti hu
रखता हूं
रखती हूं""")
    + rf"|(?:{_LINE} (?:ko |को )?)?{_HANG}{_DO}(?: (?:the |this )?{_LINE})?"
    + r")(?![^ ])"
)
_DONE = re.compile(
    r"(?<![^ ])(?:"
    + _phrases("""im done
i am done
we are done
all done
nothing else
nothing more
nothing
thats all
that is all
thats it
that is it
that will be all
thatll be all
problem solved
it is resolved
its resolved
my problem is resolved
problem is resolved
resolved
bas itna hi
itna hi
bas
aur kuch nahi
aur kuchh nahi
kuch aur nahi
kuch nahi
nahi chahiye
kaam ho gaya
ho gaya
ho gayi
बस इतना ही
इतना ही
बस
और कुछ नहीं
कुछ और नहीं
कुछ नहीं
नहीं चाहिए
काम हो गया
हो गया
हो गई
हल हो गई
हल हो गया""")
    + r")(?![^ ])"
)
_THANKS = frozenset(normalise("thank thanks thankyou dhanyavad dhanyawad shukriya धन्यवाद शुक्रिया थैंक्स थैंक थैंक्यू").split())
_FILL = frozenset(
    normalise(
        "yes yeah yep ok okay alright all right sure please now then you can it is so very much a lot for your my the and no "
        "help good great have nice day well sir madam maam perfect fine i just chahiye "
        "haan han haa ji haanji theek thik hai hain accha acha achha to toh ab aap mera meri samasya problem koi aur nahi yu "
        "हां जी ठीक है हैं अच्छा तो अब आप मेरा मेरी समस्या ओके यू प्लीज नहीं और कोई यस नो"
    ).split()
)
_KEEP = re.compile(
    rf"(?<![^ ])(?:(?:dont|do not|not|never|mat|na|मत|ना) (?:\S+ )?{_HANG}|{_HANG} (?:\S+ )?(?:mat|nahi|na|mt|मत|नहीं|ना)|"
    r"(?:dont|do not) (?:hang up|end))(?![^ ])"
)


def read(text: str) -> Wish | None:
    norm = " ".join(t for t in normalise(text).split() if t != "|")
    if not norm or _KEEP.search(norm):
        return None
    rest, ends = _END.subn(" ", norm)
    rest, done = _DONE.subn(" ", rest)
    left = rest.split()
    if any(t not in _FILL and t not in _THANKS for t in left):
        return None
    if ends:
        return Wish.END
    if done:
        return Wish.DONE
    return Wish.THANKS if _THANKS & set(left) else None
