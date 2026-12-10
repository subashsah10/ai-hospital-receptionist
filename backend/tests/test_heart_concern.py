"""A vague heart concern is asked about once. Acute symptoms still escalate at once."""

import pytest

from app.safety.red_flag_gate import Answer, Category, Decision, evaluate, join_pieces, parse_routine

VAGUE = [
    "I have a problem in my heart", "heart problem", "heart issue", "heart checkup", "I need a heart check-up",
    "I am a heart patient", "mujhe dil ki problem hai", "dil ki bimari hai", "heart mein dikkat hai",
    "मुझे दिल की बीमारी है", "मेरे हार्ट में प्रॉब्लम है",
]
ACUTE = [
    "I have chest pain", "mujhe chest mein dard ho raha hai", "I can't breathe", "he fainted", "my heart hurts",
    "I have a heart problem and chest pain", "heart problem hai aur saans nahi aa rahi", "I think it is a heart attack",
    "दिल में दर्द हो रहा है", "heart patient hoon, behosh ho gaya tha",
]
ROUTINE = [
    "no", "nahi", "routine", "It's just routine", "no, it is not serious, I just want an appointment",
    "it is not serious, I just want an appointment", "no chest pain, just a checkup",
    "no chest pain, tightness or dizziness", "I don't have any pain or dizziness",
    "nahi, bas appointment chahiye", "sirf checkup karwana hai", "dard nahi hai, routine checkup hai",
    "नहीं, बस अपॉइंटमेंट चाहिए", "दर्द नहीं है", "yes, it is a routine visit", "my heart problem is routine",
]
SOFT = ["it's not serious", "nothing serious", "I am fine", "serious nahi hai"]
UNCLEAR = [
    # A denial, but "breathing problem" is too far from its "no" for the red-flag rule. Kept cautious on purpose.
    "no chest pain, tightness, dizziness or breathing problem",
    "yes", "haan", "maybe a little", "a little tightness", "no chest pain but I feel dizzy", "not serious but my chest feels tight",
    "no, it hurts a lot", "it is serious", "I don't know", "pata nahi", "chakkar aa raha hai", "routine but I have chest pain",
    "thoda dard hai", "no, my chest feels odd", "hmm", "", "just an appointment, I am sweating a lot", "सांस लेने में तकलीफ है",
]


@pytest.mark.parametrize("text", VAGUE)
def test_vague_heart_concern_is_asked_about(text):
    r = evaluate(text)
    assert (r.decision, r.category) == (Decision.CLARIFY, Category.HEART_CONCERN)


@pytest.mark.parametrize("text", ACUTE)
def test_acute_symptoms_still_escalate_at_once(text):
    assert evaluate(text).decision is Decision.ESCALATE


@pytest.mark.parametrize("text", ["I want to see a heart doctor", "cardiology appointment tomorrow", "dil ke doctor se milna hai"])
def test_asking_for_a_heart_doctor_is_clear(text):
    assert evaluate(text).decision is Decision.CLEAR


@pytest.mark.parametrize(
    "text,expected", [(t, a) for a, texts in ((Answer.ROUTINE, ROUTINE), (Answer.SOFT, SOFT), (Answer.UNCLEAR, UNCLEAR)) for t in texts]
)
def test_answers_are_read_conservatively(text, expected):
    assert parse_routine(text) is expected


@pytest.mark.parametrize("answer", ["no", "it is not serious, I just want an appointment", "nahi, bas appointment chahiye"])
async def test_routine_answer_unlocks_booking_and_is_not_asked_again(api, answer):
    j = await api.registered()
    assert (await api.say(j, "I have a problem in my heart"))["decision"] == "CLARIFY"
    assert (await api.say(j, answer))["decision"] == "CLEAR"
    assert (await api.say(j, "I need an appointment for my heart problem"))["decision"] == "CLEAR"
    a = await api.confirmed(j, (await api.slots())[0])
    await api.book(j, a, status=200)
    assert await api.sql("SELECT id FROM escalations WHERE journey_id = :j", j=j) == []
    # Calling it routine never hides a real red flag later in the call.
    assert (await api.say(j, "now I have chest pain"))["escalation"]["urgency"] == "URGENT"


@pytest.mark.parametrize("answer", ["yes", "a little tightness", "no chest pain but I feel dizzy", "pata nahi", "kal milna hai"])
async def test_symptoms_or_doubt_escalate(api, answer):
    j = await api.journey()
    await api.say(j, "heart problem")
    assert (await api.say(j, answer))["escalation"]["urgency"] == "URGENT"


async def test_soft_reassurance_is_asked_again_then_needs_a_clear_answer(api):
    j = await api.journey()
    await api.say(j, "heart problem")
    assert (await api.say(j, "it is not serious"))["decision"] == "CLARIFY"
    assert (await api.say(j, "no"))["decision"] == "CLEAR"
    j = await api.journey()
    await api.say(j, "heart problem")
    decisions = [(await api.say(j, "I am fine"))["decision"] for _ in range(3)]
    assert decisions == ["CLARIFY", "CLARIFY", "ESCALATE"]


async def test_words_begun_before_the_question_are_not_an_answer(api):
    """Seen in a live call: a pause split one sentence, and its second half escalated 0.1 s after the question."""
    async def early(j, text):
        return (await api.call("POST", "/safety/utterance", 200, json=dict(
            journey_id=j, text=text, is_partial=False, heard_question=False))).json()

    j = await api.journey()
    await api.say(j, "my chest feels odd")
    assert (await early(j, "since yesterday evening"))["decision"] == "CLARIFY"
    assert (await api.say(j, "no"))["decision"] == "CLEAR"
    # A red flag counts whether or not the question was heard, and it cannot be repeated for ever.
    j = await api.journey()
    await api.say(j, "my chest feels odd")
    assert (await early(j, "and I can't breathe"))["escalation"]["reason"] == "BREATHING"
    j = await api.journey()
    await api.say(j, "my chest feels odd")
    assert [(await early(j, "hello hello"))["decision"] for _ in range(3)] == ["CLARIFY", "CLARIFY", "ESCALATE"]


async def test_not_serious_also_gets_one_more_question_for_the_chest(api):
    j = await api.journey()
    await api.say(j, "I have a problem in my chest")
    assert (await api.say(j, "it is not serious"))["decision"] == "CLARIFY"
    assert (await api.say(j, "no, it is just a routine checkup"))["decision"] == "CLEAR"


@pytest.mark.parametrize(
    "pieces,decision",
    [
        (("I have a problem.", "In my heart."), Decision.CLARIFY), (("I have chest", "pain"), Decision.ESCALATE),
        (("I have.", "Chest pain."), Decision.ESCALATE), (("No.", "Chest pain."), Decision.ESCALATE),
        (("मुझे सीने में।", "दर्द हो रहा है।"), Decision.ESCALATE), (("I want a doctor.", "Tomorrow."), Decision.CLEAR),
    ],
)
def test_sentences_split_by_a_pause(pieces, decision):
    assert evaluate(join_pieces(*pieces)).decision is decision
