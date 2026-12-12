"""Deterministic red-flag gate. No LLM, no I/O.

Runs on every transcript chunk (partials included) before any LLM or tool call,
and again immediately before a booking commits.

Decisions
  ESCALATE  a red flag, caller distress, or a request for a human
  CLARIFY   a red-flag phrase that appears to be negated ("no chest pain"), or a
            worrying word with no full rule match ("my chest feels odd"). The
            caller is asked directly and is never just assumed to be safe.
  CLEAR     nothing matched. This means "no rule fired", not "medically safe".

Matching is on normalised text, in English, Hindi (Devanagari) and Hinglish.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum


class Decision(StrEnum):
    ESCALATE = "ESCALATE"
    CLARIFY = "CLARIFY"
    CLEAR = "CLEAR"


class Urgency(StrEnum):
    URGENT = "URGENT"
    ROUTINE = "ROUTINE"


class Category(StrEnum):
    CHEST_PAIN = "CHEST_PAIN"
    BREATHING = "BREATHING"
    STROKE = "STROKE"
    UNCONSCIOUS = "UNCONSCIOUS"
    SEIZURE = "SEIZURE"
    PREGNANCY_BLEEDING = "PREGNANCY_BLEEDING"
    HEAVY_BLEEDING = "HEAVY_BLEEDING"
    ALLERGIC_SWELLING = "ALLERGIC_SWELLING"
    POISONING = "POISONING"
    SELF_HARM = "SELF_HARM"
    HEART_CONCERN = "HEART_CONCERN"  # "a heart problem" with no acute symptom; never escalates by itself
    DISTRESS = "DISTRESS"
    HUMAN_REQUEST = "HUMAN_REQUEST"


@dataclass(frozen=True)
class GateResult:
    decision: Decision
    category: Category | None = None
    urgency: Urgency | None = None
    negated: bool = False  # CLARIFY only: the caller denied the symptom


# --- normalisation -----------------------------------------------------------

# Long, distinctive words where one STT or typing slip should still match.
_FUZZY = (
    "breathing", "breathe", "breathless", "unconscious", "seizure", "seizures",
    "bleeding", "swelling", "swollen", "suicide", "poison", "poisoned",
    "pregnant", "pregnancy", "paralysis", "collapsed", "fainted", "convulsion",
    "behosh", "receptionist",
)
_FUZZY_SET = frozenset(_FUZZY)
# Real words that sit one edit from a fuzzy target and must be left alone.
_FUZZY_SKIP = frozenset({"breath", "breather", "breathed", "breeding", "swelled", "fainter", "prison"})

_APOSTROPHES = re.compile(r"[‘’ʼ'`]")
_CLAUSE = re.compile(r"[,.;:!?।…\n]+")
_JUNK = re.compile(r"[^0-9a-zऀ-ॿ| ]+")


def _distance_at_most(a: str, b: str, limit: int) -> bool:
    if abs(len(a) - len(b)) > limit:
        return False
    before: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, before[j - 2] + 1)  # swapped neighbours
            cur.append(cost)
        before, prev = prev, cur
    return prev[-1] <= limit


def _canonical(token: str) -> str:
    if len(token) < 5 or token in _FUZZY_SET or token in _FUZZY_SKIP or not token.isascii():
        return token
    for word in _FUZZY:
        limit = 2 if len(word) >= 9 else 1
        if token[0] == word[0] and _distance_at_most(token, word, limit):
            return word
    return token


def normalise(text: str) -> str:
    """Lowercase, fold spelling variants, and mark clause breaks with '|'."""
    text = unicodedata.normalize("NFKD", text).lower()
    # Drop nukta and zero-width characters; fold chandrabindu into anusvara.
    text = text.replace("़", "").replace("‌", "").replace("‍", "")
    text = text.replace("ँ", "ं")
    text = _APOSTROPHES.sub("", text)
    # Strip Latin combining accents, keep Devanagari vowel signs.
    text = "".join(c for c in text if not "̀" <= c <= "ͯ")
    text = _CLAUSE.sub(" | ", text)
    text = _JUNK.sub(" ", text)
    text = re.sub(r"([a-z])\1{2,}", r"\1\1", text)  # "pleaaase" -> "pleaase"
    return " ".join(_canonical(t) for t in text.split())


# --- pattern helpers ---------------------------------------------------------


def _alt(words: str) -> str:
    """'a b_c' -> whole-word alternation; '_' stands for a space."""
    parts = sorted((w.replace("_", " ") for w in words.split()), key=len, reverse=True)
    return "(?:" + "|".join(parts) + ")"


def _near(a: str, b: str, gap: int = 3) -> str:
    """a and b in either order, at most `gap` words apart, in one clause."""
    mid = rf"(?: [^ |]+){{0,{gap}}} "
    return f"(?:{a}{mid}{b}|{b}{mid}{a})"


def _then(a: str, b: str, gap: int = 3) -> str:
    return rf"{a}(?: [^ |]+){{0,{gap}}} {b}"


_NAHI = _alt("nahi nahin nahee nai nhi nahii na नहीं नही ना")
_CANT = _alt("cant cannot can_not couldnt unable not isnt stopped")

_CHEST = _alt(
    "chest cheast chst ches chhaati chhaatee seena seene sina sine seeney chhati chaati chati chhaati "
    "सीना सीने छाती चेस्ट"
)
_PAIN = _alt(
    "pain pains paining painful pane ache aches aching hurt hurts hurting tight tightness "
    "pressure heaviness heavy crushing squeezing dard dardh drd jakdan bhari bhaari bharipan dabav "
    "burning discomfort sitting elephant weight stabbing jalan chubhan jakad jakda bhaaripan bhaareepan sharp "
    "दर्द दरद पेन जकडन भारी भारीपन दबाव जलन चुभन जकड"
)
_HEART = _alt("heart dil दिल हार्ट")
_BREATH = _alt("breath breathe breathing saans sans saas saansh सांस सास श्वास")
_BREATH_BAD = _alt(
    "difficulty difficult trouble problem problems struggling struggle hard harder short shortness severe "
    "gasping heavy pareshani taklif takleef taqleef takleeef dikkat diqqat mushkil phool phul fool ful ruk rukh "
    "ghut atak तकलीफ दिक्कत मुश्किल परेशानी फूल रुक घुट अटक"
)
_BLOOD = _alt("blood bleeding bleed khoon khun खून ब्लीडिंग रक्तस्राव")
_FLOW = _alt(
    "bleeding bleed beh bah behe nikal nikla aa aana ruk rukna rook losing loss pouring gushing "
    "बह निकल आ रुक ब्लीडिंग"
)
_MUCH = _alt(
    "heavy heavily lot lots severe severely much nonstop profuse profusely bahut bohot bahot bohat "
    "zyada jyada zyaada kaafi tez बहुत ज्यादा काफी तेज हैवी"
)
_PREGNANT = _alt("pregnant pregnancy garbhvati garbhwati pet_se प्रेग्नेंट प्रेगनेंट प्रेग्नेंसी गर्भवती गर्भ")
_FACE = _alt(
    "face lips lip tongue throat mouth chehra chehre honth hoth hont jeebh jibh zubaan gala gale "
    "muh munh चेहरा चेहरे होंठ होठ जीभ गला गले मुंह"
)
_SWELL = _alt("swelling swollen swell swelled puffed puffy sujan soojan suj sooj sujj sujh सूजन सूज")
_SIDE = _alt("one_side left_side right_side ek_taraf ek_side aadha adha एक_तरफ एक_साइड आधा")
_WEAK = _alt(
    "weak weakness numb numbness paralysed paralyzed sunn sun kamzor kamjor सुन्न कमजोर"
)
_SWALLOWED = _alt(
    "drank drunk drink swallowed swallow ate eaten consumed took taken pi pee piya kha khaa khaya "
    "khaliya nigal पी पिया खा खाया निगल"
)
_TOXIN = _alt(
    "cleaner detergent sanitizer sanitiser petrol thinner mosquito_liquid chuhe_maarne rat_poison चूहे_मारने "
    "poison poisoned poisonous phenyl phenol bleach acid pesticide insecticide harpic kerosene zeher "
    "zahar jahar jeher zehar keetnashak जहर फिनाइल कीटनाशक तेजाब"
)

_PILLS = _alt(
    "tablets tablet pills medicines medicine goliyan goliyaan goliya goli dawaiyan dawai dawaiya strip strips "
    "गोलियां गोली दवाइयां दवाई दवा स्ट्रिप"
)
_MANY = _alt(
    "bunch lot lots many all whole entire full handful bottle strip extra sari saari saare sara saara poori puri "
    "pura poora bahut bohot dher सारी सारे पूरी पूरा बहुत ढेर"
)


@dataclass(frozen=True)
class _Rule:
    category: Category
    pattern: re.Pattern[str]
    # False when the words already contain a "not" ("saans nahi aa rahi").
    negatable: bool = True


def _r(category: Category, pattern: str, negatable: bool = True) -> _Rule:
    return _Rule(category, re.compile(rf"(?<![^ ]){pattern}(?![^ ])"), negatable)


# Order matters only for which category is reported first.
_RULES: tuple[_Rule, ...] = (
    # Self-harm
    _r(Category.SELF_HARM, _alt("suicide suicidal khudkushi khudkhushi aatmahatya atmahatya खुदकुशी आत्महत्या सुसाइड")),
    _r(Category.SELF_HARM, _then(_alt("kill killing hurt hurting harm harming cut cutting end ending"), _alt("myself himself herself themselves my_life his_life her_life their_life"), 1)),
    _r(Category.SELF_HARM, _then(_alt("want wanna going"), _alt("die"), 2)),
    _r(Category.SELF_HARM, _then(_alt("dont do_not"), _alt("live be_alive"), 3), negatable=False),
    _r(Category.SELF_HARM, _then(_alt("jeena jina जीना"), _NAHI, 2), negatable=False),
    _r(Category.SELF_HARM, _then(_NAHI, _alt("jeena jina जीना"), 1), negatable=False),
    _r(Category.SELF_HARM, _then(_alt("marna mar_jana मरना मर_जाना"), _alt("chahta chahti chahata hai चाहता चाहती है"), 1)),
    _r(Category.SELF_HARM, _then(_alt("apni अपनी"), _alt("jaan जान"), 0) + r"(?: [^ |]+){0,2} " + _alt("de dena le lena दे देना ले लेना")),
    _r(Category.SELF_HARM, _alt("end_it_all end_it better_off_dead cant_go_on_living cant_go_on_anymore cant_go_on_like_this no_reason_to_live self_harm take_my_own_life take_my_life")),
    _r(Category.SELF_HARM, _alt("dont do_not") + r"(?: [^ |]+){0,3} " + _alt("be_here_anymore be_here_any_more exist wake_up_again"), negatable=False),
    _r(Category.SELF_HARM, _then(_alt("zindagi jindagi life khud_ko apne_aap_ko जिंदगी खुद_को अपने_आप_को"), _alt("khatam khatm maar nuksan nuksaan nuqsan खत्म मार नुकसान"), 2)),
    _r(Category.SELF_HARM, _then(_alt("jeene jine जीने"), _NAHI, 4), negatable=False),
    # Breathing
    _r(Category.BREATHING, _then(_CANT, _BREATH, 3), negatable=False),
    _r(Category.BREATHING, _then(_BREATH, _NAHI, 2), negatable=False),
    _r(Category.BREATHING, _then(_NAHI, _BREATH, 1), negatable=False),
    _r(Category.BREATHING, _near(_BREATH, _BREATH_BAD, 4)),
    _r(Category.BREATHING, _near(_BREATH, _alt("tez fast rapid rapidly तेज"), 2)),
    _r(Category.BREATHING, _alt("out_of_breath gasping turning_blue turned_blue neela_pad नीला_पड cant_get_air breathless breathlessness suffocating choking dam_ghut दम_घुट")),
    # Chest
    _r(Category.CHEST_PAIN, _near(_CHEST, _PAIN, 6)),
    _r(Category.CHEST_PAIN, _alt("heart_attack haart_attack hart_attack dil_ka_daura हार्ट_अटैक दिल_का_दौरा")),
    _r(Category.CHEST_PAIN, _near(_HEART, _PAIN, 3)),
    # Stroke
    _r(Category.STROKE, _alt("stroke paralysis lakwa laqwa lakva लकवा स्ट्रोक पैरालिसिस")),
    _r(Category.STROKE, _near(_alt("face mouth chehra chehre muh munh चेहरा मुंह"), _alt("droop drooping drooped droopy crooked twisted tedha teda tedhaa latak टेढा लटक"), 4)),
    _r(Category.STROKE, _near(_alt("speech words zubaan zaban जुबान"), _alt("slurred slurring slurry garbled ladkhada larkhara लडखडा"), 3)),
    _r(Category.STROKE, _near(_SIDE, _WEAK, 6)),
    _r(Category.STROKE, _then(_alt("mouth face muh munh मुंह"), _alt("one_side to_the_side ek_taraf एक_तरफ"), 4)),
    _r(Category.STROKE, _then(_alt("arm leg hand side"), _alt("limp"), 3)),
    _r(Category.STROKE, _near(_alt("face arm leg haath hath pair chehra हाथ पैर चेहरा"), _alt("numb paralysed paralyzed sunn सुन्न"), 4)),
    _r(Category.STROKE, _then(_alt("face arm leg side haath hath pair हाथ पैर"), _alt("not_moving isnt_moving wont_move hil_nahi हिल_नहीं"), 3), negatable=False),
    _r(Category.STROKE, _then(_alt("bol बोल"), _NAHI, 1) + " " + _alt("pa paa पा"), negatable=False),
    _r(Category.STROKE, _then(_alt("cant cannot unable"), _alt("speak talk lift_his_arm lift_her_arm lift_my_arm move_his_arm move_her_arm move_my_arm"), 2), negatable=False),
    # Unconscious
    _r(Category.UNCONSCIOUS, _alt("unconscious behosh behoshi behosh fainted collapsed passed_out blacked_out बेहोश बेहोशी")),
    _r(Category.UNCONSCIOUS, _then(_alt("not isnt wont"), _alt("waking wake responding respond conscious"), 2), negatable=False),
    _r(Category.UNCONSCIOUS, _then(_alt("hosh होश"), _NAHI, 2), negatable=False),
    _r(Category.UNCONSCIOUS, _then(_alt("uth उठ"), _NAHI, 1) + " " + _alt("raha rahi rahe रहा रही रहे"), negatable=False),
    # Seizure
    _r(Category.SEIZURE, _alt("seizure seizures convulsion convulsions convulsing fits mirgi दौरे मिर्गी मिरगी सीजर")),
    _r(Category.SEIZURE, _near(_alt("daura daure dauraa दौरा"), _alt("pad par pada pade aa aaya पड पडा पडे आ आया"), 2)),
    _r(Category.SEIZURE, _alt("foaming froth frothing jhaag jhag झाग jhatke jhatka झटके")),
    _r(Category.SEIZURE, _near(_alt("shaking jerking kaanp kanp कांप"), _alt("uncontrollably violently whole_body pura_shareer poora_sharir पूरा_शरीर"), 3)),
    # Bleeding
    _r(Category.PREGNANCY_BLEEDING, _near(_PREGNANT, _BLOOD, 12)),
    _r(Category.HEAVY_BLEEDING, _near(_MUCH, _alt("bleeding bleed ब्लीडिंग रक्तस्राव"), 3)),
    _r(Category.HEAVY_BLEEDING, _near(_MUCH, _BLOOD, 2) + r"(?: [^ |]+){0,3} " + _FLOW),
    _r(Category.HEAVY_BLEEDING, _then(_alt("losing lost"), _alt("blood"), 4)),
    _r(Category.HEAVY_BLEEDING, _near(_alt("blood bleeding khoon khun खून"), _alt("everywhere soaked har_jagah khoon_hi_khoon हर_जगह"), 4)),
    _r(Category.HEAVY_BLEEDING, _then(_alt("keeps still"), _alt("bleeding"), 1)),
    _r(Category.HEAVY_BLEEDING, _then(_alt("khoon khun खून"), _alt("ruk band रुक बंद"), 1) + "(?: hi| ही| bhi| भी) " + _NAHI, negatable=False),
    _r(Category.HEAVY_BLEEDING, _alt("khoon_hi_khoon खून_ही_खून")),
    _r(Category.HEAVY_BLEEDING, _near(_alt("bleeding blood"), _alt("wont_stop not_stopping doesnt_stop isnt_stopping cant_stop"), 3), negatable=False),
    _r(Category.HEAVY_BLEEDING, _then(_alt("khoon khun bleeding खून ब्लीडिंग"), _NAHI, 2) + " " + _alt("ruk rukta band रुक रुकता बंद"), negatable=False),
    _r(Category.HEAVY_BLEEDING, _then(_alt("khoon khun bleeding खून ब्लीडिंग"), _alt("ruk band रुक बंद"), 1) + " " + _NAHI, negatable=False),
    _r(Category.HEAVY_BLEEDING, _near(_alt("vomiting coughing ulti khansi उल्टी खांसी"), _alt("blood khoon khun खून"), 3)),
    # Allergy
    _r(Category.ALLERGIC_SWELLING, _near(_FACE, _SWELL, 5)),
    _r(Category.ALLERGIC_SWELLING, _then(_alt("throat gala गला"), _alt("closing closed close tightening band_ho बंद_हो"), 3)),
    _r(Category.ALLERGIC_SWELLING, _alt("anaphylaxis anaphylactic")),
    _r(Category.ALLERGIC_SWELLING, _near(_alt("severe serious bad"), _alt("allergic_reaction"), 1)),
    # Poisoning
    _r(Category.POISONING, _near(_SWALLOWED, _TOXIN, 4)),
    _r(Category.POISONING, _alt("poison poisoned zeher zahar jahar जहर overdose overdosed ओवरडोज")),
    _r(Category.POISONING, _then(_SWALLOWED, _alt("too_many whole_bottle whole_strip"), 3)),
    _r(Category.POISONING, _then(_SWALLOWED, _MANY, 2) + r"(?: [^ |]+){0,4} " + _PILLS),
    _r(Category.POISONING, _then(_MANY, _PILLS, 3) + r"(?: [^ |]+){0,3} " + _SWALLOWED),
    _r(Category.POISONING, _near(_alt("sleeping_pills sleeping_tablets neend_ki_goli neend_ki_goliyan neend_ki_dawai नींद_की_गोली नींद_की_गोलियां"), _SWALLOWED, 3)),
    _r(Category.POISONING, _near(_alt("saanp samp snake सांप"), _alt("bite bit bitten kaat kata kaata काट काटा"), 3)),
    # Distress
    _r(Category.DISTRESS, _alt("emergency emergancy imergency emergensi इमरजेंसी आपातकाल ambulance एम्बुलेंस एंबुलेंस bachao बचाओ")),
    _r(Category.DISTRESS, _alt("going_to_die gonna_die somebody_help someone_help koi_hai_please koi_madad कोई_मदद")),
    _Rule(Category.DISTRESS, re.compile(r"^(?:(?:please|help|me|someone|somebody|koi|hai|hello|\|) ?)*help(?: (?:please|help|me|\|))*$")),
    _r(Category.DISTRESS, _alt("dying mar_raha mar_rahi mar_jayega mar_jayegi मर_रहा मर_रही मर_जाएगा मर_जाएगी")),
    _r(Category.DISTRESS, _alt("help_help panicking panic_attack i_am_scared im_so_scared madad_karo madad_kijiye jaldi_kuch_karo मदद_करो मदद_कीजिए जल्दी_कुछ_करो")),
    _r(Category.DISTRESS, _alt("bacha_lo bacha_lijiye bacha_do save_him save_her save_my बचा_लो बचा_लीजिए बचा_दो")),
    _r(Category.DISTRESS, _near(_alt("haalat halat condition tabiyat हालत तबीयत"), _alt("bigad nazuk serious critical worsening बिगड नाजुक सीरियस"), 3)),
    # Human request
    _r(
        Category.HUMAN_REQUEST,
        _then(
            _alt("talk speak connect transfer baat bat want need give बात"),
            _alt("human person agent reception front_desk receptionist operator staff representative nurse someone_real somebody_real"),
            4,
        ),
        negatable=False,
    ),
    _r(
        Category.HUMAN_REQUEST,
        _then(
            _alt("reception receptionist staff insaan insan aadmi admi nurse operator kisi_se रिसेप्शन रिसेप्शनिस्ट स्टाफ इंसान आदमी नर्स ऑपरेटर किसी_से"),
            _alt("baat bat bulao bulaiye connect phone_dijiye phone_do फोन_दीजिए फोन_दो बात बुलाओ बुलाइए कनेक्ट"),
            3,
        ),
        negatable=False,
    ),
    _r(Category.HUMAN_REQUEST, _then(_alt("dont not nahi नहीं"), _alt("machine robot bot computer मशीन रोबोट"), 5), negatable=False),
    _r(Category.HUMAN_REQUEST, _then(_alt("machine robot bot computer मशीन रोबोट"), _NAHI, 4), negatable=False),
    _r(Category.HUMAN_REQUEST, _alt("real_person real_human human_please not_a_robot not_a_machine"), negatable=False),
)

# --- suspicion tier ----------------------------------------------------------
# Full rules cannot list every way to describe an emergency. A worrying word
# that is not part of a routine phrase gets one direct question (CLARIFY).

_ROUTINE_PHRASES = re.compile(
    r"(?<![^ ])(?:"
    r"(?:chest|seene ka|chhati ka|सीने का|छाती का|चेस्ट) (?:x ray|xray|ct|scan|physician|specialist|doctor|department|clinic|एक्सरे|एक्स रे)"
    r"|(?:blood|khoon ki|khoon ka|khun ki|khun ka|खून की|खून का|ब्लड) "
    r"(?:test|tests|report|reports|sample|samples|pressure|sugar|bank|group|donation|work|jaanch|janch|जांच|टेस्ट|रिपोर्ट)"
    r"|(?:breathing|breath) (?:test|exercise|exercises)"
    r"|pulmonary function"
    r")(?![^ ])"
)

# A place name, not a cry for help. Still worth one question, so not CLEAR.
_EMERGENCY_PLACE = re.compile(
    r"(?<![^ ])(?:emergency|इमरजेंसी) (?:department|dept|ward|gate|room|block|building|entrance|contact|वार्ड|विभाग|गेट)(?![^ ])"
)

_SUSPECT: tuple[_Rule, ...] = (
    _r(Category.DISTRESS, "emergencyplace"),
    _r(Category.CHEST_PAIN, _CHEST),
    _r(Category.PREGNANCY_BLEEDING, _alt("spotting स्पॉटिंग")),
    _r(Category.POISONING, _alt("pesticide insecticide keetnashak phenyl kerosene कीटनाशक फिनाइल")),
    _r(Category.SEIZURE, _alt("daura दौरा")),
    _r(Category.UNCONSCIOUS, _alt("faint fainting")),
    _r(Category.STROKE, _then(_alt("body shareer sharir haath hath pair शरीर हाथ पैर"), _alt("stopped_working kaam_karna_band काम_करना_बंद"), 4)),
    _r(Category.BREATHING, _alt("asthma inhaler dama अस्थमा इनहेलर दमा breath breathe breathing saans saansein sansein ghutan ghabrahat oxygen सांस सांसें घुटन घबराहट ऑक्सीजन")),
    _r(Category.HEAVY_BLEEDING, _alt("blood bleeding bleed bleeds khoon khun खून ब्लीडिंग")),
    _r(
        Category.UNCONSCIOUS,
        _alt(
            "not_moving isnt_moving not_opening fell_down dizzy chakkar gir_gaya gir_gaye gir_gayi gir_gyi gir_gaya "
            "lying_on_the_floor unresponsive चक्कर गिर_गया गिर_गए गिर_गई"
        ),
    ),
    _r(Category.UNCONSCIOUS, _then(_alt("aankh aankhen ankh आंख आंखें"), _alt("nahi palat नहीं पलट"), 2), negatable=False),
    _r(Category.SEIZURE, _alt("stiff jerking jerks twitching akad akda अकड अकडा अकड_रहा ainth ऐंठ")),
    _r(
        Category.STROKE,
        _then(_alt("cant cannot unable not"), _alt("raise lift move walk stand see"), 2), negatable=False,
    ),
    _r(Category.STROKE, _alt("talking_funny bolna_band बोलना_बंद limp dikhna_band दिखना_बंद")),
    _r(Category.STROKE, _then(_alt("haath hath pair hand arm leg हाथ पैर"), _NAHI, 3), negatable=False),
    _r(Category.ALLERGIC_SWELLING, _alt("hives stung puffed tongue jeebh जीभ swelling swollen sujan soojan सूजन")),
    _r(Category.POISONING, _then(_alt("child baby toddler kid son daughter bachche bacche bachcha beta beti बच्चे बच्चा बेटे बेटी"), _alt("drank swallowed nigal pi_liya kha_liya पी_लिया खा_लिया निगल"), 4)),
    # "kuch galat khaya", "galti se dawai kha li": asked about even when denied ("kuch galat nahi khaya").
    _r(Category.POISONING, _near(_alt("galat galti_se ulta_seedha ulta_sidha गलत गलती_से उल्टा_सीधा"), _SWALLOWED, 4)),
    _r(Category.POISONING, _then(_alt("swallowed drank"), _alt("something"), 1)),
    _r(Category.POISONING, _then(_alt("ate eaten"), _alt("something_wrong something_bad something_strange"), 1)),
    _r(Category.SELF_HARM, _alt("blade blades ji_sakta ji_sakti जी_सकता जी_सकती give_up_on_life hopeless")),
    _r(Category.UNCONSCIOUS, _alt("dizziness lightheaded light_headed")),
    _r(Category.DISTRESS, _alt("oh_god oh_my_god hey_bhagwan he_bhagwan हे_भगवान send_someone send_somebody kisi_ko_bhejo किसी_को_भेजो")),
    # Last, so any more specific worry above is the one asked about.
    _r(
        Category.HEART_CONCERN,
        _near(
            _alt("heart cardiac dil दिल हार्ट कार्डियक"),
            _alt(
                "problem problems issue issues trouble concern condition disease patient weak check checkup "
                "dikkat taklif takleef pareshani bimari beemari mareez kamzor kharab jaanch janch "
                "समस्या दिक्कत तकलीफ परेशानी बीमारी मरीज कमजोर खराब जांच चेकअप चेक प्रॉब्लम प्रोब्लम इशू"
            ),
            3,
        ),
    ),
)


# --- negation ----------------------------------------------------------------
# A match counts as negated only if nothing but filler lies between it and the
# negation, in the same clause. "chest pain hai appointment nahi chahiye" and
# "no I have chest pain" must both stay red flags.

_PRE_NEG = frozenset("no not dont doesnt didnt havent hasnt never without isnt nahi nahin koi_nahi".split())
_PRE_FILL = frozenset(
    "have has having had any a an the feel feeling feels got get getting real severe experiencing "
    "in my his her currently".split()
)
_POST_NEG = frozenset("nahi nahin nahee nai nhi nahii नहीं नही".split())
_POST_FILL = frozenset(
    "ho hota hoti hua hui raha rahi hai bilkul to toh abhi ab bhi mujhe koi jaisa kuch "
    "हो होता होती हुआ हुई रहा रही है बिल्कुल तो अभी अब भी मुझे कोई कुछ".split()
)
# "chest pain nahi ja raha" means the pain is not going away.
_PERSISTS = frozenset(
    "ja jaa jata jaata jati ruk rukta ruka kam theek thik band sah seh bardasht "
    "जा जाता जाती रुक रुकता कम ठीक बंद सह बर्दाश्त".split()
)


def _negated(text: str, start: int, end: int) -> bool:
    before = text[:start].split("|")[-1].split()
    for tok in reversed(before[-5:]):
        if tok in _PRE_NEG:
            return True
        if tok not in _PRE_FILL:
            break

    after = text[end:].split("|")[0].split()
    for i, tok in enumerate(after[:6]):
        if tok in _POST_NEG:
            return not any(t in _PERSISTS for t in after[i + 1 : i + 3])
        if tok not in _POST_FILL:
            break
    return False


def evaluate(text: str) -> GateResult:
    """Classify one transcript chunk. Pure and deterministic."""
    norm = _EMERGENCY_PLACE.sub("emergencyplace", normalise(text))
    if not norm:
        return GateResult(Decision.CLEAR)

    negated: Category | None = None
    human = False
    for rule in _RULES:
        for m in rule.pattern.finditer(norm):
            if rule.negatable and _negated(norm, m.start(), m.end()):
                negated = negated or rule.category
                continue
            if rule.category is Category.HUMAN_REQUEST:
                human = True
                continue
            return GateResult(Decision.ESCALATE, rule.category, Urgency.URGENT)

    # An explicit request for a person outranks asking a clarifying question.
    if human:
        urgency = Urgency.URGENT if negated else Urgency.ROUTINE
        return GateResult(Decision.ESCALATE, Category.HUMAN_REQUEST, urgency)
    if negated:
        return GateResult(Decision.CLARIFY, negated, Urgency.URGENT, negated=True)

    rest = _ROUTINE_PHRASES.sub("|", norm)
    for rule in _SUSPECT:
        # This concern only leads to a question, so it may span "I have a problem. In my heart."
        where = rest.replace("| ", "") if rule.category is Category.HEART_CONCERN else rest
        if m := rule.pattern.search(where):
            rest = where
            denied = rule.negatable and _negated(rest, m.start(), m.end())
            return GateResult(Decision.CLARIFY, rule.category, Urgency.URGENT, negated=denied)
    return GateResult(Decision.CLEAR)


def join_pieces(*pieces: str) -> str:
    """One sentence from pieces split by the caller's pauses.

    Speech recognition ends each piece with a full stop, which would hide "I have a problem. In my heart."
    The stops are dropped, unless the pieces are a red flag only with them: "No. Chest pain."
    """
    whole = " ".join(p.strip() for p in pieces if p.strip())
    if evaluate(whole).decision is Decision.ESCALATE:
        return whole
    return " ".join(p.strip(" .,;।…") for p in pieces if p.strip(" .,;।…"))


# --- answers to the heart and chest question ---------------------------------


class Answer(StrEnum):
    ROUTINE = "ROUTINE"  # denies symptoms now, or says it is only a routine visit
    SOFT = "SOFT"  # "it is not serious": reassuring, but not a denial. Ask once more.
    UNCLEAR = "UNCLEAR"  # anything else, including yes. Escalate.


_ACUTE = re.compile(
    r"(?<![^ ])(?:" + "|".join((
        _PAIN, _BREATH, _SWELL,
        _alt(
            "dizzy dizziness lightheaded faint fainting fainted sweating sweaty vomiting numb numbness palpitations "
            "breathless chakkar behosh paseena ghabrahat dhadkan चक्कर बेहोश पसीना घबराहट धडकन"
        ),
    )) + r")(?![^ ])"
)
_SEVERITY = re.compile(
    r"(?<![^ ])" + _alt("serious severe urgent emergency critical bad worse worst terrible gambhir khatarnak सीरियस गंभीर इमरजेंसी खतरनाक अर्जेंट") + r"(?![^ ])"
)
_UNSURE = re.compile(
    r"(?<![^ ])" + _alt(
        "not_sure dont_know do_not_know maybe may_be perhaps might sometimes little bit slight slightly mild somewhat "
        "shayad pata_nahi thoda thodi thodasa halka halki kabhi_kabhi शायद पता_नहीं थोडा थोडी हल्का हल्की कभी_कभी"
    ) + r"(?![^ ])"
)
_VISIT = _alt("appointment checkup check_up consultation visit booking doctor अपॉइंटमेंट चेकअप डॉक्टर")
_ROUTINE_VISIT = re.compile(
    r"(?<![^ ])(?:" + _alt("routine regular checkup check_up follow_up रूटीन राउटीन रेगुलर चेकअप फॉलोअप") + "|"
    + _then(_alt("just only sirf bas keval सिर्फ बस केवल"), _VISIT, 5) + r")(?![^ ])"
)
_FINE = re.compile(r"(?<![^ ])" + _alt("im_fine i_am_fine im_okay i_am_okay im_ok i_am_ok theek_hoon thik_hu theek_hu ठीक_हूं") + r"(?![^ ])")
_LIST = frozenset(
    "or and nor ya aur chest heart any kind of such like that so too very really right now at all anything "
    "seene mein me mujhe या और कोई सीने में मुझे".split()
)


def _denied(text: str, start: int, end: int) -> bool:
    """Like _negated, but "no chest pain, tightness or dizziness" denies the whole list."""

    def skip(tok: str, fill: frozenset[str]) -> bool:
        return tok in fill or tok in _LIST or bool(_ACUTE.fullmatch(tok) or _SEVERITY.fullmatch(tok))

    for tok in reversed(text[:start].replace(" |", "").split()[-10:]):
        if tok in _PRE_NEG or tok == "nothing":
            return True
        if not skip(tok, _PRE_FILL):
            break
    after = text[end:].replace(" |", "").split()
    for i, tok in enumerate(after[:10]):
        if tok in _POST_NEG:
            return not any(t in _PERSISTS for t in after[i + 1 : i + 3])
        if not skip(tok, _POST_FILL) and tok not in ("aa", "lene", "आ", "लेने"):
            break
    return False


def parse_routine(text: str) -> Answer:
    """Read the reply to "any chest pain, tightness, dizziness or trouble breathing now, or is it routine?"

    One symptom that is not denied, any doubt, or a plain yes is UNCLEAR.
    """
    norm = normalise(text)
    result = evaluate(text)
    if result.decision is Decision.ESCALATE or _UNSURE.search(norm):
        return Answer.UNCLEAR
    symptoms = [_denied(norm, m.start(), m.end()) for m in _ACUTE.finditer(norm)]
    severity = [_denied(norm, m.start(), m.end()) for m in _SEVERITY.finditer(norm)]
    if not all(symptoms) or not all(severity):
        return Answer.UNCLEAR
    routine = bool(_ROUTINE_VISIT.search(norm))
    worry = None if result.negated or result.category is Category.HEART_CONCERN else result.category
    if worry and not symptoms and not (worry is Category.CHEST_PAIN and routine):
        return Answer.UNCLEAR  # some other worrying word, such as "my chest feels odd"
    tokens = [t for t in norm.split() if t != "|"]
    if symptoms or routine or (tokens and tokens[0] in _NO and not {"help", "madad", "jaldi", "मदद", "जल्दी"} & set(tokens)):
        return Answer.ROUTINE
    return Answer.SOFT if severity or _FINE.search(norm) else Answer.UNCLEAR


# --- short answers -----------------------------------------------------------

_YES = frozenset(
    "yes yeah yep yup sure correct right confirm confirmed ok okay haan han haa ha haanji hanji ji sahi "
    "theek thik bilkul हां हा जी सही ठीक बिल्कुल ओके कन्फर्म".split()
)
_NO = frozenset("no nope nah not nahi nahin nai nhi na नहीं नही ना wrong galat गलत".split())
_ANSWER_FILL = frozenset(
    "please it is its thats that the book booking go ahead do i am im fine kar karo kardo do dijiye "
    "kijiye hai he hain sab wo woh yeh ye madam sir maam thank you thanks dhanyavad shukriya all good "
    "कर करो दो दीजिए कीजिए है हैं सब वो यह ये मैडम सर धन्यवाद शुक्रिया बुक करें".split()
)


def parse_yes_no(text: str) -> bool | None:
    """True/False only for an unambiguous short answer; otherwise None.

    "yes but make it 5 pm" returns None, so a correction never confirms a booking.
    """
    tokens = [t for t in normalise(text).split() if t != "|"]
    yes = any(t in _YES for t in tokens)
    no = any(t in _NO for t in tokens)
    if yes == no:
        return None
    if any(t not in _YES and t not in _NO and t not in _ANSWER_FILL for t in tokens):
        return None
    return yes
