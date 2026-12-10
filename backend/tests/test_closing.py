"""Asking whether to hang up, hanging up, and not hanging up by mistake."""

import pytest

from app.orchestrator.choice import pick
from app.orchestrator.closing import Wish, read
from app.orchestrator.llm import Reply
from app.rag.knowledge import Doc
from tests.test_journeys import book_as_new_patient, call, desk, verified  # noqa: F401

END = [
    "bye", "Okay, bye.", "goodbye", "yes, disconnect", "Yes please disconnect the call.", "you can disconnect now", "hang up",
    "theek hai, kaat do", "haan kaat do", "phone rakh do", "call kaat dijiye", "ठीक है, काट दो", "हां, डिस्कनेक्ट कर दीजिए",
    "nothing else, bye", "No, nothing else. Thank you, bye.", "thank you so much, bye bye", "कॉल काट दीजिए", "बाय",
    "ठीक है disconnect कर दो",
]
DONE = ["I'm done", "nothing else", "No, that's all, thank you", "bas itna hi", "aur kuch nahi", "nahi, aur kuch nahi chahiye", "बस इतना ही", "और कुछ नहीं, धन्यवाद"]
THANKS = ["thank you", "okay thanks", "dhanyavad", "धन्यवाद"]
NEITHER = [
    "don't disconnect", "please do not hang up", "kaatna mat", "call mat kaato", "disconnect mat karo", "अभी मत काटो", "before I say bye, what is my bill",
    "nothing is working", "I want to cut short my visit", "yes", "no", "haan", "can I get a band aid", "that's all wrong",
    "I'm done with my blood test, is the report ready", "kal ka appointment", "", "disconnect nahi karna",
]


@pytest.mark.parametrize("text,wish", [(t, w) for w, ts in ((Wish.END, END), (Wish.DONE, DONE), (Wish.THANKS, THANKS), (None, NEITHER)) for t in ts])
def test_closing_words(text, wish):
    assert read(text) is wish


async def finished(d):
    await book_as_new_patient(d, at="16:30")
    out = await d.say("yes")
    assert "Has your problem been resolved? Would you like me to disconnect the call" in out.reply and not out.end_call


@pytest.mark.parametrize("words", ["yes, disconnect", "I'm done", "bye", "nothing else", "theek hai, kaat do", "yes", "ok thank you"])
async def test_finished_booking_asks_then_hangs_up(desk, words):  # noqa: F811
    await finished(desk)
    asked = len(desk.llm.seen)
    out = await desk.say(words)
    assert out.end_call and ("Goodbye" in out.reply or "नमस्ते" in out.reply) and len(desk.llm.seen) == asked


async def test_a_bare_no_is_checked_because_it_is_ambiguous(desk):  # noqa: F811
    await finished(desk)
    out = await desk.say("no")
    assert "disconnect the call now" in out.reply and not out.end_call
    out = await desk.say("no")
    assert "What can I help you with" in out.reply and not out.end_call
    out = await desk.say("bye")
    assert out.end_call


async def test_another_request_continues_the_call(desk):  # noqa: F811
    d = desk
    await finished(d)
    d.llm.then(call("prep_guide", procedure="PREP-ECG"))
    out = await d.say("yes, how do I prepare for an ECG")
    assert not out.end_call and "No fasting" in out.reply and out.reply.endswith("is there anything else I can help with?")
    assert "Has your problem" not in out.reply  # the long question is asked once


async def test_model_can_notice_they_are_done_but_the_server_asks_first(desk):  # noqa: F811
    d = desk
    d.llm.then(call("finish_call"))
    out = await d.say("I think my work here is complete for today")
    assert "Would you like me to disconnect" in out.reply and not out.end_call
    d.llm.then(call("finish_call"))
    assert (await d.say("go ahead and close it from your side")).end_call


async def test_goodbye_in_the_middle_of_a_booking_books_nothing(desk):  # noqa: F811
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="CARDIOLOGY", exact_time="10:30"), lambda r: call("propose_appointment", slot_id=r["slots"][0]["slot_id"]))
    assert "Shall I confirm" in (await d.say("a heart doctor at 10:30")).reply
    out = await d.say("bye")
    assert "have not saved or booked" in out.reply and not out.end_call
    out = await d.say("yes")  # means "disconnect", not "book"
    assert out.end_call and await d.appointments() == []


async def test_an_open_emergency_is_never_hung_up_on(desk):  # noqa: F811
    d = desk
    await d.say("I have chest pain")
    for words in ("bye", "yes, disconnect", "thank you"):
        out = await d.say(words)
        assert not out.end_call and "112" in out.reply


async def test_speaking_over_the_goodbye(desk):  # noqa: F811
    d = desk
    assert (await d.say("bye")).end_call
    assert (await d.say("thank you")).end_call
    d.llm.then(Reply("Which day suits you?"))
    assert not (await d.say("wait, I also need an appointment")).end_call


async def test_model_wording_cannot_replace_the_closing_question(desk):  # noqa: F811
    d = desk
    d.engine.knowledge.docs = [Doc("FAQ-001", "Parking", "Basement.", "1.0", 0.5)]
    for words in ("Parking is in the basement. Is there anything else?", "Parking is in the basement."):
        d.s.pending, d.s.wrapped = None, False
        d.llm.then(call("search_knowledge", query="parking"), Reply(words))
        out = await d.say("where do I park")
        assert out.reply.startswith("Parking is in the basement. Has your problem") and out.citations == ["FAQ-001"]
    d.s.pending = None
    d.llm.then(Reply("Goodbye, have a nice day!"))
    out = await d.say("that was useful to know")
    assert "disconnect the call" in out.reply and not out.end_call


# --- words begun before our reply was heard ----------------------------------------


async def test_yes_begun_before_the_read_back_does_not_book(desk):  # noqa: F811
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="CARDIOLOGY", exact_time="11:30"), lambda r: call("propose_appointment", slot_id=r["slots"][0]["slot_id"]))
    read_back = (await d.say("a heart doctor at 11:30")).reply
    assert (await d.engine.turn(d.s, "yes", heard=False)).reply == read_back and await d.appointments() == []
    assert "is booked for" in (await d.say("yes")).reply


async def test_heart_concern_then_routine_goes_on_to_cardiology(desk):  # noqa: F811
    d = desk
    out = await d.say("I have a problem in my heart")
    assert "dizziness or trouble breathing right now" in out.reply and d.llm.seen == []
    assert "dizziness" in (await d.engine.turn(d.s, "since some days", heard=False)).reply  # the live-call bug
    d.llm.then(call("request_staff", urgency="URGENT", reason="CHEST_PAIN"), call("find_slots", department="CARDIOLOGY"))
    out = await d.say("it is not serious, I just want an appointment")
    assert out.reply.startswith("Thank you for telling me. I have Dr. Demo Kavita Menon") and d.s.urgent_escalation is None
    assert "denied any acute symptom" in d.llm.seen[-1][0]
    assert "112" in (await d.say("wait, now I have chest pain")).reply


async def test_model_can_still_insist_on_an_emergency_after_a_denial(desk):  # noqa: F811
    d = desk
    await d.say("heart problem")
    d.llm.then(Reply("Which day would you like?"))
    await d.say("routine")
    d.llm.then(*[call("request_staff", urgency="URGENT", reason="CHEST_PAIN")] * 2)
    assert "112" in (await d.say("my left arm has gone strange and cold")).reply


async def test_heart_concern_with_symptoms_escalates(desk):  # noqa: F811
    await desk.say("mujhe dil ki problem hai")
    out = await desk.say("haan, chakkar aa raha hai")
    assert out.source == "SAFETY_RULE" and "112" in out.reply and desk.s.urgent_escalation


# --- choosing a time just read out ----------------------------------------------------


SPOKEN = [{"slot_id": n, "starts_at": f"2030-01-07T{h}:00+05:30"} for n, h in ((7, "10:00"), (8, "10:30"), (9, "16:00"))]


@pytest.mark.parametrize(
    "text,slot",
    [
        ("The first one is fine.", 7), ("pehla wala theek hai", 7), ("पहला वाला ठीक है।", 7), ("second one please", 8), ("the last one", 9),
        ("10:30", 8), ("10 AM please", 7), ("10:30 wala kar do", 8), ("दस बजे", 7), ("saadhe das baje", 8), ("ten thirty", 8), ("4 baje", 9),
        ("the third one", 9), ("at 4 PM", 9),
        ("11 AM", None), ("the first one but with another doctor", None), ("10 or 10:30", None), ("yes", None), ("not the first one", None),
        ("the first one on Friday", None), ("that one", None), ("", None), ("my father is 10", None),
    ],
)
def test_choice_of_a_spoken_time(text, slot):
    assert pick(text, SPOKEN) == slot


async def test_choosing_a_time_needs_no_model(desk):  # noqa: F811
    d = desk
    await verified(d, "0000000003")
    d.llm.then(call("find_slots", department="ORTHOPAEDICS"))
    await d.say("a bone doctor please")
    second, asked = list(d.s.offered)[1], len(d.llm.seen)
    out = await d.say("the second one")
    assert "I can book" in out.reply and len(d.llm.seen) == asked and d.s.pending["kind"] == "ACTION"
    assert "is booked for" in (await d.say("yes")).reply and (await d.appointments())[0][1] == second


async def test_moving_an_appointment_is_left_to_the_model(desk):  # noqa: F811
    d = desk
    d.llm.then(call("find_slots", department="ORTHOPAEDICS"))
    await d.say("I want to reschedule my bone doctor visit")
    asked = len(d.llm.seen)
    d.llm.then(Reply("Please share your number."))
    await d.say("the first one")
    assert len(d.llm.seen) == asked + 1


async def test_model_that_only_describes_a_proposal_is_told_to_make_it(desk):  # noqa: F811
    d = desk
    await verified(d, "0000000003")
    d.llm.then(call("find_slots", department="ORTHOPAEDICS"))
    await d.say("a bone doctor please")
    slot = next(iter(d.s.offered))
    d.llm.then(Reply("10 बजे का समय प्रस्तावित कर रहा हूँ। क्या यह सही है?"), call("propose_appointment", slot_id=slot))
    out = await d.say("I will come at the earliest of those")
    assert "Shall I confirm" in out.reply and "did not call a tool" in d.llm.seen[-1][0]


async def test_red_flag_split_by_a_pause_is_caught_across_turns(desk):  # noqa: F811
    d = desk
    assert (await d.say("mere papa ka khoon")).source == "SAFETY_RULE"  # a worrying word: asked about, not escalated
    assert d.s.urgent_escalation is None
    out = await d.engine.turn(d.s, "bahut zyada beh raha hai", heard=False)
    assert "112" in out.reply and d.s.urgent_escalation


async def test_heart_problem_split_across_turns_gets_the_question(desk):  # noqa: F811
    d = desk
    d.llm.then(Reply("I am sorry to hear that. What is the problem?"))
    await d.say("I have a problem.")
    assert "dizziness or trouble breathing right now" in (await d.engine.turn(d.s, "In my heart.", heard=False)).reply
    # The same words said after hearing our reply are a new sentence.
    assert d.s.clarifying == "HEART_CONCERN"
