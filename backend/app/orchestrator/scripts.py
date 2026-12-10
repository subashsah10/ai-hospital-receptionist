"""Fixed replies in English and Hindi. Safety wording never comes from the LLM.

TEAM REVIEW NEEDED before any real use: emergency numbers and all Hindi text.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
EMERGENCY_NUMBER = "112"
MENTAL_HEALTH_LINE = "14416"

T: dict[str, dict[str, str]] = {
    "greeting": {
        "en": "Hello, this is the hospital's AI receptionist. I can help with appointments, bills and report status. How can I help?",
        "hi": "नमस्ते, मैं अस्पताल की एआई रिसेप्शनिस्ट हूं। मैं अपॉइंटमेंट, बिल और रिपोर्ट की स्थिति में मदद कर सकती हूं। बताइए?",
    },
    "urgent": {
        "en": f"This could be an emergency. Please call {EMERGENCY_NUMBER} now or go to the nearest emergency department. Do not wait for us. I have sent an urgent request to our staff, but you are not connected to anyone yet.",
        "hi": f"यह इमरजेंसी हो सकती है। कृपया अभी {EMERGENCY_NUMBER} पर कॉल करें या सबसे नजदीकी इमरजेंसी विभाग जाएं। हमारा इंतजार न करें। मैंने स्टाफ को जरूरी सूचना भेजी है, लेकिन अभी आप किसी से जुड़े नहीं हैं।",
    },
    "urgent_unsent": {
        "en": f"This could be an emergency. Please call {EMERGENCY_NUMBER} now or go to the nearest emergency department. I could not reach our staff system, so please do not wait for us.",
        "hi": f"यह इमरजेंसी हो सकती है। कृपया अभी {EMERGENCY_NUMBER} पर कॉल करें या सबसे नजदीकी इमरजेंसी विभाग जाएं। मैं स्टाफ तक सूचना नहीं भेज पाई, इसलिए हमारा इंतजार न करें।",
    },
    "self_harm": {
        "en": f"I am really glad you told me. You deserve support right now. If you are in immediate danger, please call {EMERGENCY_NUMBER}. You can talk to a counsellor at any time on {MENTAL_HEALTH_LINE}. If you can, stay with someone you trust. I have sent an urgent request to our staff, but you are not connected to anyone yet.",
        "hi": f"अच्छा हुआ आपने मुझे बताया। आपको अभी मदद मिलनी चाहिए। अगर तुरंत खतरा है तो कृपया {EMERGENCY_NUMBER} पर कॉल करें। आप किसी भी समय {MENTAL_HEALTH_LINE} पर काउंसलर से बात कर सकते हैं। हो सके तो किसी भरोसेमंद व्यक्ति के साथ रहें। मैंने स्टाफ को जरूरी सूचना भेजी है, लेकिन अभी आप किसी से जुड़े नहीं हैं।",
    },
    "waiting": {
        "en": f"Your urgent request is with our staff, but no one has answered yet. If this is an emergency, please call {EMERGENCY_NUMBER} now. I cannot do routine tasks until staff review this.",
        "hi": f"आपकी जरूरी सूचना स्टाफ के पास है, लेकिन अभी किसी ने जवाब नहीं दिया है। अगर इमरजेंसी है तो कृपया अभी {EMERGENCY_NUMBER} पर कॉल करें। स्टाफ के देखने तक मैं दूसरे काम नहीं कर सकती।",
    },
    "timed_out": {
        "en": f"I am sorry, our staff have not responded in time and you are not connected to anyone. Please call {EMERGENCY_NUMBER} now or go to the nearest emergency department.",
        "hi": f"माफ कीजिए, स्टाफ ने समय पर जवाब नहीं दिया और आप किसी से जुड़े नहीं हैं। कृपया अभी {EMERGENCY_NUMBER} पर कॉल करें या सबसे नजदीकी इमरजेंसी विभाग जाएं।",
    },
    "acknowledged": {
        "en": f"A staff member has seen your request. This demo cannot connect the call. If this is an emergency, please call {EMERGENCY_NUMBER} now.",
        "hi": f"एक स्टाफ सदस्य ने आपकी सूचना देख ली है। इस डेमो में कॉल जोड़ी नहीं जा सकती। अगर इमरजेंसी है तो कृपया अभी {EMERGENCY_NUMBER} पर कॉल करें।",
    },
    "staff_closed": {
        "en": "Our staff have reviewed your request. What can I help you with now?",
        "hi": "हमारे स्टाफ ने आपकी सूचना देख ली है। अब मैं आपकी क्या मदद करूं?",
    },
    "human_ack": {
        "en": "The front desk has seen your request. This demo cannot connect the call, so I can keep helping you here.",
        "hi": "फ्रंट डेस्क ने आपका अनुरोध देख लिया है। इस डेमो में कॉल जोड़ी नहीं जा सकती, इसलिए मैं यहां मदद कर सकती हूं।",
    },
    "missed": {"en": "Sorry, I missed that. Could you say it again?", "hi": "माफ कीजिए, मैं सुन नहीं पाई। क्या आप फिर से कहेंगे?"},
    "clarify": {
        "en": "Before we continue, I need to check. Is anyone having {symptom} right now? Please say yes or no.",
        "hi": "आगे बढ़ने से पहले मुझे पूछना है। क्या अभी किसी को {symptom} है? कृपया हां या नहीं कहें।",
    },
    "clarify_heart": {
        "en": "I can help with that. First, a quick safety check. Is anyone having chest pain, tightness, dizziness or trouble breathing right now? Say yes if so, or say routine if you only need an appointment.",
        "hi": "मैं मदद कर सकती हूं। पहले एक जरूरी सवाल। क्या अभी किसी को सीने में दर्द, जकड़न, चक्कर या सांस लेने में तकलीफ है? अगर है तो हां कहें, और अगर सिर्फ अपॉइंटमेंट चाहिए तो रूटीन कहें।",
    },
    "clarify_heart_again": {
        "en": "I want to be sure you are safe. Is anyone having chest pain, tightness, dizziness or trouble breathing right now? Please say yes or no.",
        "hi": "मैं पक्का करना चाहती हूं कि आप सुरक्षित हैं। क्या अभी किसी को सीने में दर्द, जकड़न, चक्कर या सांस लेने में तकलीफ है? कृपया हां या नहीं कहें।",
    },
    "wrap_up": {
        "en": "Has your problem been resolved? Would you like me to disconnect the call, or is there anything else I can help with?",
        "hi": "क्या आपकी समस्या हल हो गई? क्या मैं कॉल काट दूं, या आपको और कोई मदद चाहिए?",
    },
    "wrap_up_short": {
        "en": "Shall I disconnect the call, or is there anything else I can help with?",
        "hi": "क्या मैं कॉल काट दूं, या आपको और कोई मदद चाहिए?",
    },
    "confirm_end": {
        "en": "All right. Shall I disconnect the call now? Please say yes or no.",
        "hi": "ठीक है। क्या मैं अब कॉल काट दूं? कृपया हां या नहीं कहें।",
    },
    "confirm_end_unfinished": {
        "en": "We have not finished, so I have not saved or booked that. Shall I disconnect the call? Please say yes or no.",
        "hi": "अभी काम पूरा नहीं हुआ है, इसलिए मैंने यह सेव या बुक नहीं किया है। क्या मैं कॉल काट दूं? कृपया हां या नहीं कहें।",
    },
    "goodbye": {
        "en": "Thank you for calling. Take care. Goodbye.",
        "hi": "कॉल करने के लिए धन्यवाद। अपना ख्याल रखिए। नमस्ते।",
    },
    "continue": {"en": "What can I help you with?", "hi": "बताइए, मैं क्या मदद करूं?"},
    "clarified": {"en": "Thank you for telling me.", "hi": "बताने के लिए धन्यवाद।"},
    "human": {
        "en": "I have asked the front desk to help you. This is a request, so you are not connected yet. I can keep helping while you wait.",
        "hi": "मैंने फ्रंट डेस्क से आपकी मदद के लिए कहा है। यह सिर्फ अनुरोध है, अभी आप जुड़े नहीं हैं। तब तक मैं आपकी मदद कर सकती हूं।",
    },
    "human_timed_out": {
        "en": "I am sorry, the front desk has not answered yet, and you are not connected to anyone. You can come to the front desk, or I can keep helping you here.",
        "hi": "माफ कीजिए, फ्रंट डेस्क ने अभी जवाब नहीं दिया है और आप किसी से जुड़े नहीं हैं। आप फ्रंट डेस्क पर आ सकते हैं, या मैं यहां मदद कर सकती हूं।",
    },
    "advice": {
        "en": "I cannot give medical advice, suggest medicines or explain results. A doctor should answer that. Would you like me to book an appointment or ask a nurse to help?",
        "hi": "मैं इलाज की सलाह नहीं दे सकती, दवा नहीं बता सकती और रिपोर्ट नहीं समझा सकती। इसका जवाब डॉक्टर देंगे। क्या मैं अपॉइंटमेंट बुक करूं या नर्स से मदद के लिए कहूं?",
    },
    "unknown": {
        "en": "I do not have approved information about that, so I will not guess. Would you like me to ask the front desk?",
        "hi": "मेरे पास इसकी स्वीकृत जानकारी नहीं है, इसलिए मैं अंदाजा नहीं लगाऊंगी। क्या मैं फ्रंट डेस्क से पूछूं?",
    },
    "ask_phone": {"en": "Please tell me your ten-digit mobile number.", "hi": "कृपया अपना दस अंकों का मोबाइल नंबर बताइए।"},
    "phone_more": {"en": "Go on, please tell me the remaining digits.", "hi": "जी, बाकी अंक भी बताइए।"},
    "phone_again": {
        "en": "Sorry, I did not get ten digits. Please say the whole mobile number again.",
        "hi": "माफ कीजिए, मुझे दस अंक नहीं मिले। कृपया पूरा मोबाइल नंबर फिर से बताइए।",
    },
    "otp_sent": {
        "en": "I found a record. I have sent a simulated verification code. Please type it in the box on your screen. Do not say it aloud.",
        "hi": "मुझे रिकॉर्ड मिला है। मैंने एक सिम्युलेटेड वेरिफिकेशन कोड भेजा है। कृपया उसे स्क्रीन पर बॉक्स में टाइप करें। उसे बोलें नहीं।",
    },
    "otp_not_aloud": {
        "en": "Please do not say the code. Type it in the box on your screen.",
        "hi": "कृपया कोड बोलें नहीं। उसे स्क्रीन पर बॉक्स में टाइप करें।",
    },
    "otp_ok": {"en": "Thank you, you are verified.", "hi": "धन्यवाद, आपका वेरिफिकेशन हो गया है।"},
    "otp_bad": {"en": "That code is not correct. Please try again.", "hi": "यह कोड सही नहीं है। कृपया फिर से कोशिश करें।"},
    "otp_locked": {
        "en": "That code no longer works, so I cannot open this record. I can send a new code or ask the front desk to help.",
        "hi": "यह कोड अब काम नहीं करेगा, इसलिए मैं रिकॉर्ड नहीं खोल सकती। मैं नया कोड भेज सकती हूं या फ्रंट डेस्क से मदद मांग सकती हूं।",
    },
    "need_verification": {
        "en": "I need to verify you first. Please tell me your registered ten-digit mobile number.",
        "hi": "पहले मुझे आपका वेरिफिकेशन करना होगा। कृपया अपना रजिस्टर्ड दस अंकों का मोबाइल नंबर बताइए।",
    },
    "reg_readback": {
        "en": "Let me check. Your name is {name}, you were born in {year}, and your mobile number ends in {last}. Is that correct? Please say yes or no.",
        "hi": "मैं दोहरा देती हूं। आपका नाम {name} है, जन्म का साल {year} है और मोबाइल नंबर के आखिरी अंक {last} हैं। क्या यह सही है? कृपया हां या नहीं कहें।",
    },
    "reg_consent": {
        "en": "May I save these details to create your hospital record? Please say yes or no.",
        "hi": "क्या मैं आपका अस्पताल रिकॉर्ड बनाने के लिए यह जानकारी सेव करूं? कृपया हां या नहीं कहें।",
    },
    "reg_done": {"en": "Thank you, you are registered.", "hi": "धन्यवाद, आपका रजिस्ट्रेशन हो गया है।"},
    "reg_fix": {"en": "No problem. What should I correct: the name, the year of birth or the mobile number?", "hi": "कोई बात नहीं। क्या ठीक करना है: नाम, जन्म का साल या मोबाइल नंबर?"},
    "reg_declined": {
        "en": "That is fine. I have not saved your details. I cannot book without a record, but the front desk can help you in person.",
        "hi": "ठीक है। मैंने आपकी जानकारी सेव नहीं की है। रिकॉर्ड के बिना मैं बुकिंग नहीं कर सकती, लेकिन फ्रंट डेस्क आपकी मदद कर सकता है।",
    },
    "book_readback": {
        "en": "I can book {doctor} on {when}. Shall I confirm? Please say yes or no.",
        "hi": "मैं {doctor} के साथ {when} का अपॉइंटमेंट बुक कर सकती हूं। क्या मैं पक्का कर दूं? कृपया हां या नहीं कहें।",
    },
    "move_readback": {
        "en": "I can move your appointment to {doctor} on {when}. Shall I confirm? Please say yes or no.",
        "hi": "मैं आपका अपॉइंटमेंट {doctor} के साथ {when} पर बदल सकती हूं। क्या मैं पक्का कर दूं? कृपया हां या नहीं कहें।",
    },
    "booked": {
        "en": "Your appointment with {doctor} is booked for {when}. Please arrive 15 minutes early. May I send you a simulated text message with the details?",
        "hi": "{doctor} के साथ {when} का आपका अपॉइंटमेंट बुक हो गया है। कृपया 15 मिनट पहले आएं। क्या मैं इसकी जानकारी का सिम्युलेटेड मैसेज भेजूं?",
    },
    "moved": {
        "en": "Your appointment is now with {doctor} on {when}. Please arrive 15 minutes early. May I send you a simulated text message with the details?",
        "hi": "आपका अपॉइंटमेंट अब {doctor} के साथ {when} पर है। कृपया 15 मिनट पहले आएं। क्या मैं इसकी जानकारी का सिम्युलेटेड मैसेज भेजूं?",
    },
    "offer": {
        "en": "I have {doctor} on {day} at {times}. Which time would you like?",
        "hi": "{doctor} के साथ {day} को {times} का समय खाली है। आपको कौन सा समय चाहिए?",
    },
    "offer_one": {
        "en": "I have {doctor} on {day} at {times}. Would you like that time?",
        "hi": "{doctor} के साथ {day} को {times} का समय खाली है। क्या यह समय ठीक है?",
    },
    "no_slots": {"en": "I have no free times then. Which other day would suit you?", "hi": "उस समय कोई अपॉइंटमेंट खाली नहीं है। और कौन सा दिन ठीक रहेगा?"},
    "other_doctor": {"en": "That doctor has no free time then.", "hi": "उस समय वह डॉक्टर उपलब्ध नहीं हैं।"},
    "other_time": {"en": "Nothing is free at the time you asked for.", "hi": "आपके बताए समय पर कुछ खाली नहीं है।"},
    "not_found": {
        "en": "I could not find a record for you. If you are new here, please tell me your full name and year of birth.",
        "hi": "मुझे आपका रिकॉर्ड नहीं मिला। अगर आप नए हैं, तो कृपया अपना पूरा नाम और जन्म का साल बताइए।",
    },
    "not_booked": {"en": "All right, I have not booked or changed anything. What would you like instead?", "hi": "ठीक है, मैंने कुछ बुक या बदला नहीं है। आप क्या चाहेंगे?"},
    "slot_gone": {
        "en": "I am sorry, that time was just taken, so nothing has been booked or changed. Shall I look for another time?",
        "hi": "माफ कीजिए, वह समय अभी किसी और ने ले लिया, इसलिए कुछ बुक या बदला नहीं गया है। क्या मैं दूसरा समय देखूं?",
    },
    "sms_done": {"en": "Done. The simulated message is in the inbox on your screen.", "hi": "हो गया। सिम्युलेटेड मैसेज आपकी स्क्रीन के इनबॉक्स में है।"},
    "sms_no": {"en": "All right, I will not send a message.", "hi": "ठीक है, मैं मैसेज नहीं भेजूंगी।"},
    "his_down": {
        "en": "I am sorry, I could not confirm that with the hospital system, so please do not treat it as done. Shall I try again or ask the front desk to help?",
        "hi": "माफ कीजिए, मैं अस्पताल के सिस्टम से इसकी पुष्टि नहीं कर पाई, इसलिए इसे पूरा न मानें। क्या मैं फिर कोशिश करूं या फ्रंट डेस्क से मदद मांगूं?",
    },
    "his_down_handoff": {
        "en": "The hospital system is still not responding. I have asked the front desk to help. You are not connected to anyone yet, and nothing new has been confirmed.",
        "hi": "अस्पताल का सिस्टम अभी भी जवाब नहीं दे रहा है। मैंने फ्रंट डेस्क से मदद मांगी है। अभी आप किसी से जुड़े नहीं हैं और कुछ नया पक्का नहीं हुआ है।",
    },
    "llm_down": {
        "en": "I am sorry, I am having trouble right now. Please say that again in a moment, or say receptionist for the front desk.",
        "hi": "माफ कीजिए, अभी थोड़ी दिक्कत है। कृपया थोड़ी देर में फिर से कहें, या फ्रंट डेस्क के लिए रिसेप्शनिस्ट कहें।",
    },
    "rephrase": {"en": "Sorry, could you tell me again what you need?", "hi": "माफ कीजिए, क्या आप फिर से बता सकते हैं कि आपको क्या चाहिए?"},
    "no_visit": {"en": "I cannot find a current appointment for you.", "hi": "मुझे आपका कोई मौजूदा अपॉइंटमेंट नहीं मिला।"},
    "queue_booked": {"en": "You have not checked in yet. Your token is given at the front desk.", "hi": "आपने अभी चेक-इन नहीं किया है। टोकन फ्रंट डेस्क पर मिलेगा।"},
    "queue_wait": {"en": "Your token number is {token}. There are {ahead} patients ahead of you.", "hi": "आपका टोकन नंबर {token} है। आपसे पहले {ahead} मरीज हैं।"},
    "queue_done": {"en": "Your visit is complete. Would you like to book a follow-up appointment?", "hi": "आपकी विजिट पूरी हो गई है। क्या आप फॉलो-अप अपॉइंटमेंट बुक करना चाहेंगे?"},
    "queue_done_next": {"en": "Your last visit is complete. Your next appointment is with {doctor} on {when}.", "hi": "आपकी पिछली विजिट पूरी हो गई है। आपका अगला अपॉइंटमेंट {doctor} के साथ {when} है।"},
    "bills_due": {"en": "You have {total} rupees due: {items}. You can pay at the billing desk.", "hi": "आपके {total} रुपये बाकी हैं: {items}। आप बिलिंग डेस्क पर भुगतान कर सकते हैं।"},
    "bills_none": {"en": "You have no bills due.", "hi": "आपका कोई बिल बाकी नहीं है।"},
    "reports_none": {"en": "I cannot see any reports for you.", "hi": "मुझे आपकी कोई रिपोर्ट नहीं दिख रही है।"},
    "report_ready": {"en": "{name} is ready to collect", "hi": "{name} तैयार है"},
    "report_wait": {"en": "{name} is not ready yet", "hi": "{name} अभी तैयार नहीं है"},
    "report_tail": {"en": "I cannot explain results; your doctor will do that.", "hi": "मैं रिपोर्ट नहीं समझा सकती, वह आपके डॉक्टर बताएंगे।"},
    "prep": {"en": "Here is our approved guide for {title}. {text}", "hi": "हमारी स्वीकृत गाइड यह है, {title}। {text}"},
}

SYMPTOM = {
    "HEART_CONCERN": ("chest pain or trouble breathing", "सीने में दर्द या सांस लेने में तकलीफ"),
    "CHEST_PAIN": ("chest pain", "सीने में दर्द"),
    "BREATHING": ("trouble breathing", "सांस लेने में तकलीफ"),
    "STROKE": ("sudden weakness, numbness or trouble speaking", "अचानक कमजोरी, सुन्नपन या बोलने में दिक्कत"),
    "UNCONSCIOUS": ("fainting or trouble staying awake", "बेहोशी"),
    "SEIZURE": ("a seizure", "दौरा"),
    "HEAVY_BLEEDING": ("heavy bleeding", "बहुत ज्यादा खून बहने की समस्या"),
    "PREGNANCY_BLEEDING": ("bleeding during pregnancy", "गर्भावस्था में खून आने की समस्या"),
    "ALLERGIC_SWELLING": ("swelling of the face or throat", "चेहरे या गले में सूजन"),
    "POISONING": ("a possible poisoning", "जहर या ज्यादा दवा खाने की समस्या"),
    "SELF_HARM": ("thoughts of self-harm", "खुद को नुकसान पहुंचाने का विचार"),
    "DISTRESS": ("a medical emergency", "मेडिकल इमरजेंसी"),
}

_DAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]
_MONTHS = "जनवरी फरवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split()


def say(key: str, lang: str, **values: object) -> str:
    return T[key][lang].format(**values) if values else T[key][lang]


def day_of(starts_at: str, lang: str) -> str:
    t = datetime.fromisoformat(starts_at).astimezone(IST)
    if lang == "hi":
        return f"{_DAYS[t.weekday()]}, {t.day} {_MONTHS[t.month - 1]}"
    return f"{t:%A}, {t.day} {t:%B}"


def clock(starts_at: str, lang: str) -> str:
    t = datetime.fromisoformat(starts_at).astimezone(IST)
    minutes = f":{t:%M}" if t.minute else ""
    if lang == "hi":
        part = "सुबह" if t.hour < 12 else "दोपहर" if t.hour < 16 else "शाम"
        return f"{part} {t.hour % 12 or 12}{minutes} बजे"
    return f"{t.hour % 12 or 12}{minutes} {t:%p}"


def when(starts_at: str, lang: str) -> str:
    return f"{day_of(starts_at, lang)} {'को' if lang == 'hi' else 'at'} {clock(starts_at, lang)}"


def either(items: list[str], lang: str) -> str:
    """'a, b or c'"""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {'या' if lang == 'hi' else 'or'} {items[-1]}"
