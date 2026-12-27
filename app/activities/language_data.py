"""Curated English <-> Nepali language practice prompt cards."""

from __future__ import annotations

from dataclasses import dataclass

LANGUAGE_TOPICS: tuple[str, ...] = (
    "all",
    "everyday",
    "food",
    "travel",
    "work_study",
    "small_talk",
)


@dataclass(frozen=True, slots=True)
class LanguageCard:
    card_id: str
    topic: str
    scenario: str
    en: str
    ne_roman: str
    ne_devanagari: str
    tip: str


LANGUAGE_CARDS: tuple[LanguageCard, ...] = (
    LanguageCard(
        "lang-01",
        "everyday",
        "Greeting someone warmly",
        "How has your day been going so far?",
        "Tapaiko din ahile samma kasto chalirako chha?",
        "तपाईंको दिन अहिलेसम्म कस्तो चलिरहेको छ?",
        "Use 'Tapai' for polite/formal speech, or 'Timi' with friends.",
    ),
    LanguageCard(
        "lang-02",
        "everyday",
        "Talking about daily routines",
        "I usually wake up around seven and make tea first.",
        "Ma sadhai saat baje tira uthchhu ra pahila chiya banauchhu.",
        "म सधैं सात बजेतिर उठ्छु र पहिला चिया बनाउँछु।",
        "'Tira' means 'around/approximately' for time or places.",
    ),
    LanguageCard(
        "lang-03",
        "everyday",
        "Asking someone to repeat slowly",
        "Could you please say that again a little more slowly?",
        "Kripaya tyo pheri ali bistarai bhannu hunchha?",
        "कृपया त्यो फेरि अलि बिस्तारै भन्नुहुन्छ?",
        "'Ali bistarai' = 'a little more slowly'.",
    ),
    LanguageCard(
        "lang-04",
        "everyday",
        "Making weekend plans",
        "Do you have any plans for this weekend?",
        "Yo saptahanta ko lagi kehi yojana chha?",
        "यो सप्ताहान्तको लागि केही योजना छ?",
        "In casual Nepali, many people also say 'yo weekend ma ke plan chha?'.",
    ),
    LanguageCard(
        "lang-05",
        "food",
        "Ordering at a local cafe",
        "One plate of steamed veg momo and two cups of milk tea, please.",
        "Ek plate veg momo ra dui cup dudh chiya dinus na.",
        "एक प्लेट भेज म:म र दुई कप दूध चिया दिनुस् न।",
        "Adding 'na' at the end softens requests politely.",
    ),
    LanguageCard(
        "lang-06",
        "food",
        "Talking about spice levels",
        "I like spicy food, but not too spicy today.",
        "Malai piro khana man parchha, tara aaja dherai piro hoina.",
        "मलाई पिरो खाना मन पर्छ, तर आज धेरै पिरो होइन।",
        "'Man parchha' means 'I like it'.",
    ),
    LanguageCard(
        "lang-07",
        "food",
        "Asking for food recommendations",
        "What is a local dish you think everyone should try once?",
        "Sabai le ekchoti chakhnai parne sthaniya khana kun ho?",
        "सबैले एकचोटि चाख्नै पर्ने स्थानीय खाना कुन हो?",
        "'Chakhnu' means 'to taste/try food'.",
    ),
    LanguageCard(
        "lang-08",
        "food",
        "Complimenting a meal",
        "This tastes amazing — did you cook it yourself?",
        "Yo sarai mitho chha — tapaile aafai pakaunu bhayeko ho?",
        "यो साह्रै मिठो छ — तपाईंले आफैं पकाउनुभएको हो?",
        "'Mitho' is used for delicious food, sweet music, or nice memories.",
    ),
    LanguageCard(
        "lang-09",
        "travel",
        "Asking for directions",
        "Excuse me, how long does it take to walk to the bus stop?",
        "Hajur, bus stop samma hidna kati samaya lagchha?",
        "हजुर, बस स्टपसम्म हिँड्न कति समय लाग्छ?",
        "'Hajur' is a polite way to get attention or say 'yes?'.",
    ),
    LanguageCard(
        "lang-10",
        "travel",
        "Dream travel destination",
        "If you could take a week-long trip anywhere, where would you go?",
        "Ek hapta ko yatra ma katai jana paye, tapai kaha janu hunthyo?",
        "एक हप्ताको यात्रामा कतै जान पाए, तपाईं कहाँ जानुहुन्थ्यो?",
        "Practice answering in your target language in 2–3 sentences!",
    ),
    LanguageCard(
        "lang-11",
        "travel",
        "Talking about the weather",
        "The sky looks clear today — great weather for a walk.",
        "Aaja aakash safa dekhinchha — ghumna ko lagi ramro mausam chha.",
        "आज आकाश सफा देखिन्छ — घुम्नको लागि राम्रो मौसम छ।",
        "'Ghumna' covers strolling, sightseeing, and hanging out.",
    ),
    LanguageCard(
        "lang-12",
        "travel",
        "Checking transport prices",
        "How much is the fare to the city center?",
        "Bazar samma ko bhada kati ho?",
        "बजारसम्मको भाडा कति हो?",
        "'Bhada' means fare or rent depending on context.",
    ),
    LanguageCard(
        "lang-13",
        "work_study",
        "Explaining what you are learning",
        "I am currently learning a new skill in my free time.",
        "Ma ahile khali samaya ma naya sip sikdai chhu.",
        "म अहिले खाली समयमा नयाँ सीप सिक्दै छु।",
        "'-dai chhu' marks an ongoing action ('am ...-ing').",
    ),
    LanguageCard(
        "lang-14",
        "work_study",
        "Talking about deadlines",
        "I have a busy week ahead, so I am trying to stay organized.",
        "Yo hapta ali byasta chhu, tyasaile sabai milayera rakhna khojdai chhu.",
        "यो हप्ता अलि व्यस्त छु, त्यसैले सबै मिलाएर राख्न खोज्दै छु।",
        "'Tyasaile' means 'therefore / that is why'.",
    ),
    LanguageCard(
        "lang-15",
        "work_study",
        "Asking for study advice",
        "How do you stay focused when you feel distracted?",
        "Dhyan bhatkida tapai kasari pheri focus garnu hunchha?",
        "ध्यान भत्किँदा तपाईं कसरी फेरि फोकस गर्नुहुन्छ?",
        "Try replying with one tip in English and one in Nepali.",
    ),
    LanguageCard(
        "lang-16",
        "work_study",
        "Celebrating small progress",
        "I finally solved a problem I was stuck on since yesterday.",
        "Hijo dekhi adkiyeko samasya balla samadhan bhayo.",
        "हिजोदेखि अड्किएको समस्या बल्ल समाधान भयो।",
        "'Balla' expresses relief ('finally / at last').",
    ),
    LanguageCard(
        "lang-17",
        "small_talk",
        "Recommending a movie or show",
        "What is the last movie or series you really enjoyed?",
        "Tapaile pachhillo patak dherai man parayeko film wa series kun ho?",
        "तपाईंले पछिल्लो पटक धेरै मन पराएको फिल्म वा सिरिज कुन हो?",
        "'Pachhillo patak' = 'the last time / most recently'.",
    ),
    LanguageCard(
        "lang-18",
        "small_talk",
        "Sharing music tastes",
        "What kind of music do you listen to when you want to relax?",
        "Aaram garna man lagda tapai kasto geet sunnu hunchha?",
        "आराम गर्न मन लाग्दा तपाईं कस्तो गीत सुन्नुहुन्छ?",
        "'Man lagda' = 'when you feel like ...'.",
    ),
    LanguageCard(
        "lang-19",
        "small_talk",
        "Talking about hobbies",
        "What is a hobby you wish you had more time for?",
        "Kasto shauk ko lagi ajhai dherai samaya bhaye hunthyo jasto lagchha?",
        "कस्तो शौकको लागि अझै धेरै समय भए हुन्थ्यो जस्तो लाग्छ?",
        "'Jasto lagchha' = 'it feels like / I think'.",
    ),
    LanguageCard(
        "lang-20",
        "small_talk",
        "Describing your hometown",
        "What is one thing people always remember about where you live?",
        "Tapai basne thau ko kun kura manchhe haru sadhai samjhanchhan?",
        "तपाईं बस्ने ठाउँको कुन कुरा मान्छेहरू सधैं सम्झन्छन्?",
        "Great for describing food or scenery without sharing private addresses.",
    ),
)
