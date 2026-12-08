"""Deterministic refusal for medical-advice requests. No LLM, no I/O.

Runs after the red-flag gate. A match means the LLM is not asked to answer;
the caller gets a fixed refusal and an offer of scheduling or a nurse handoff.
"""

from __future__ import annotations

import re
from enum import StrEnum

from .red_flag_gate import _alt, _near, _then, normalise


class AdviceKind(StrEnum):
    DOSAGE = "DOSAGE"
    MEDICATION = "MEDICATION"
    LAB_INTERPRETATION = "LAB_INTERPRETATION"
    DIAGNOSIS = "DIAGNOSIS"
    TREATMENT = "TREATMENT"


_MED = _alt(
    "medicine medicines medication medications tablet tablets pill pills drug drugs antibiotic antibiotics "
    "syrup paracetamol crocin dolo ibuprofen aspirin insulin metformin dawai dawaai dawa dava davai goli "
    "दवाई दवा दवाइयां गोली टैबलेट पैरासिटामोल इंसुलिन"
)
_ASK = _alt(
    "what which should can could may shall suggest recommend prescribe tell "
    "kya kaunsi konsi kaun_si kon_si batao bataiye bata lu loon lun le "
    "क्या कौनसी कौन_सी बताओ बताइए बता लूं ले"
)
_DOSE = _alt("dose dosage doses double doubling half increase decrease reduce skip mg khurak डोज खुराक डबल")
_LAB = _alt(
    "report reports result results hemoglobin haemoglobin hb sugar cholesterol creatinine platelet platelets "
    "tsh xray scan mri ecg value values level levels रिपोर्ट शुगर हीमोग्लोबिन प्लेटलेट कोलेस्ट्रॉल"
)
_MEANING = _alt(
    "mean means meaning normal abnormal dangerous serious interpret explain high low good bad matlab samjhao "
    "samjhaiye theek thik मतलब नॉर्मल समझाओ समझाइए ठीक खतरनाक"
)
_DISEASE = _alt(
    "dengue malaria typhoid covid cancer diabetes tb pneumonia flu jaundice infection migraine disease bimari "
    "beemari डेंगू मलेरिया टाइफाइड कैंसर बीमारी शुगर इन्फेक्शन"
)
_HAVE = _alt("do_i_have is_it is_this could_it_be could_this_be have_i_got kya_mujhe kya_ye kya_yeh क्या_मुझे क्या_ये क्या_यह")


def _c(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![^ ]){pattern}(?![^ ])")


_RULES: tuple[tuple[AdviceKind, re.Pattern[str]], ...] = (
    (AdviceKind.DOSAGE, _c(_near(_DOSE, _MED, 5))),
    (AdviceKind.DOSAGE, _c(_then(_alt("how_much how_many kitni kitna कितनी कितना"), _MED, 3))),
    (AdviceKind.DOSAGE, _c(_near(_alt("double increase reduce change badha kam डबल बढा कम"), _alt("dose dosage khurak डोज खुराक"), 3))),
    (AdviceKind.MEDICATION, _c(_near(_ASK, _MED, 6))),
    (AdviceKind.MEDICATION, _c(_then(_alt("stop start take band"), _MED, 3))),
    (AdviceKind.LAB_INTERPRETATION, _c(_near(_LAB, _MEANING, 6))),
    (AdviceKind.DIAGNOSIS, _c(_then(_HAVE, _DISEASE, 4))),
    (AdviceKind.DIAGNOSIS, _c(_alt("diagnose diagnosis what_is_wrong_with_me whats_wrong_with_me what_disease kya_bimari kaunsi_bimari kya_hua_hai_mujhe mujhe_kya_hua क्या_बीमारी कौनसी_बीमारी मुझे_क्या_हुआ"))),
    (AdviceKind.TREATMENT, _c(_then(_alt("how_do_i how_to how_can_i what_is_the kaise कैसे"), _alt("treat cure treatment heal ilaj ilaaj theek इलाज ठीक"), 4))),
    (AdviceKind.TREATMENT, _c(_alt("home_remedy home_remedies gharelu_nuskha gharelu_upay घरेलू_नुस्खा घरेलू_उपाय"))),
)


def evaluate(text: str) -> AdviceKind | None:
    norm = normalise(text)
    for kind, pattern in _RULES:
        if pattern.search(norm):
            return kind
    return None
