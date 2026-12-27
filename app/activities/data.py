"""Curated prompt and trivia decks for in-chat activities."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WyrPrompt:
    prompt_id: str
    option_a: str
    option_b: str


@dataclass(frozen=True, slots=True)
class TriviaQuestion:
    question_id: str
    category: str
    question: str
    options: tuple[str, str, str, str]
    correct_index: int


WYR_PROMPTS: tuple[WyrPrompt, ...] = (
    WyrPrompt("wyr-01", "Explore the deepest ocean", "Explore outer space"),
    WyrPrompt("wyr-02", "Have a pause button for your day", "Have a 5-minute rewind button"),
    WyrPrompt("wyr-03", "Speak every human language fluently", "Play every musical instrument"),
    WyrPrompt("wyr-04", "Live in the mountains forever", "Live by the beach forever"),
    WyrPrompt("wyr-05", "Only eat sweet food for a week", "Only eat savoury food for a week"),
    WyrPrompt("wyr-06", "Never wait in a queue again", "Always find a front-row parking spot"),
    WyrPrompt("wyr-07", "Read minds for 10 minutes a day", "Be invisible for 10 minutes a day"),
    WyrPrompt("wyr-08", "Travel 100 years into the past", "Travel 100 years into the future"),
    WyrPrompt("wyr-09", "Have unlimited books", "Have unlimited music"),
    WyrPrompt(
        "wyr-10",
        "Always wake up fully rested on 4 hours of sleep",
        "Never feel tired after lunch",
    ),
    WyrPrompt("wyr-11", "Have a tiny friendly dragon", "Have a clever robot assistant"),
    WyrPrompt("wyr-12", "Give up coffee and tea for a year", "Give up streaming movies for a year"),
    WyrPrompt(
        "wyr-13",
        "Win a free round-trip flight anywhere once a year",
        "Eat free at any restaurant once a week",
    ),
    WyrPrompt("wyr-14", "Master cooking every cuisine", "Master coding any software"),
    WyrPrompt("wyr-15", "Always know when someone is lying", "Always know the best advice to give"),
    WyrPrompt("wyr-16", "Live without social media forever", "Live without gaming forever"),
    WyrPrompt("wyr-17", "Teleport anywhere within 50 km", "Fly slowly like a bicycle in the sky"),
    WyrPrompt("wyr-18", "Spend a cozy rainy weekend indoors", "Spend a sunny weekend hiking"),
    WyrPrompt(
        "wyr-19",
        "Only watch movies released before 2000",
        "Only watch movies released after 2020",
    ),
    WyrPrompt("wyr-20", "Be famous for one song", "Be quietly wealthy and completely anonymous"),
    WyrPrompt(
        "wyr-21",
        "Have momo for every meal for 3 days",
        "Have pizza for every meal for 3 days",
    ),
    WyrPrompt("wyr-22", "Remember every dream vividly", "Never forget a person's name"),
    WyrPrompt("wyr-23", "Work 4 days a week for 10 hours", "Work 5 days a week for 6 hours"),
    WyrPrompt("wyr-24", "Own a quiet bookshop-cafe", "Own a late-night street food stall"),
    WyrPrompt(
        "wyr-25",
        "See every concert live for free",
        "See every World Cup match live for free",
    ),
    WyrPrompt(
        "wyr-26",
        "Always have 100% phone battery",
        "Always have ultra-fast Wi-Fi everywhere",
    ),
    WyrPrompt("wyr-27", "Speak to animals", "Understand all ancient scripts"),
    WyrPrompt("wyr-28", "Have winter all year", "Have spring all year"),
    WyrPrompt(
        "wyr-29",
        "Relive your favourite day once a year",
        "Skip one stressful day every month",
    ),
    WyrPrompt("wyr-30", "Travel across Asia by train", "Sail across Mediterranean islands"),
    WyrPrompt(
        "wyr-31",
        "Always pick the winning trivia answer",
        "Always pick the fastest checkout lane",
    ),
    WyrPrompt("wyr-32", "Be an early bird who loves 5 AM", "Be a night owl who thrives at 2 AM"),
)


TRIVIA_QUESTIONS: tuple[TriviaQuestion, ...] = (
    TriviaQuestion(
        "trv-01",
        "Geography",
        "Which country has the only non-rectangular national flag in the world?",
        ("Bhutan", "Nepal", "Switzerland", "Vatican City"),
        1,
    ),
    TriviaQuestion(
        "trv-02",
        "Science",
        "Which planet in our solar system has the most confirmed moons?",
        ("Jupiter", "Saturn", "Uranus", "Neptune"),
        1,
    ),
    TriviaQuestion(
        "trv-03",
        "Tech",
        "What does HTTP status code 418 famously stand for?",
        ("Too Many Requests", "I'm a teapot", "Payment Required", "Gateway Timeout"),
        1,
    ),
    TriviaQuestion(
        "trv-04",
        "Sports",
        "How many players are on the field for one cricket team during play?",
        ("9", "10", "11", "12"),
        2,
    ),
    TriviaQuestion(
        "trv-05",
        "Science",
        "What is the chemical symbol for Gold?",
        ("Gd", "Go", "Ag", "Au"),
        3,
    ),
    TriviaQuestion(
        "trv-06",
        "Geography",
        "What is the capital city of Australia?",
        ("Sydney", "Melbourne", "Canberra", "Perth"),
        2,
    ),
    TriviaQuestion(
        "trv-07",
        "Tech",
        "Which programming language was created by Guido van Rossum in 1991?",
        ("Ruby", "Python", "Java", "Perl"),
        1,
    ),
    TriviaQuestion(
        "trv-08",
        "Pop Culture",
        "Which Studio Ghibli film features the spirit character No-Face?",
        ("My Neighbor Totoro", "Howl's Moving Castle", "Spirited Away", "Princess Mononoke"),
        2,
    ),
    TriviaQuestion(
        "trv-09",
        "Science",
        "How many hearts does an octopus have?",
        ("1", "2", "3", "4"),
        2,
    ),
    TriviaQuestion(
        "trv-10",
        "Sports",
        "Which country won the first-ever FIFA World Cup in 1930?",
        ("Brazil", "Uruguay", "Italy", "Argentina"),
        1,
    ),
    TriviaQuestion(
        "trv-11",
        "Geography",
        "Which river flows through Cairo?",
        ("Tigris", "Congo", "Nile", "Euphrates"),
        2,
    ),
    TriviaQuestion(
        "trv-12",
        "Tech",
        "How many bits make up one byte?",
        ("4", "8", "16", "32"),
        1,
    ),
    TriviaQuestion(
        "trv-13",
        "Science",
        "What is the hardest naturally occurring mineral on the Mohs scale?",
        ("Quartz", "Topaz", "Corundum", "Diamond"),
        3,
    ),
    TriviaQuestion(
        "trv-14",
        "General",
        "Which musical instrument has 88 keys on a standard full-size model?",
        ("Accordion", "Harpsichord", "Piano", "Celesta"),
        2,
    ),
    TriviaQuestion(
        "trv-15",
        "Geography",
        "Mount Everest lies on the border between Nepal and which region?",
        ("Sikkim", "Tibet (China)", "Bhutan", "Ladakh"),
        1,
    ),
    TriviaQuestion(
        "trv-16",
        "Tech",
        "Which protocol is used to send encrypted web traffic on port 443?",
        ("FTP", "SSH", "HTTPS", "SMTP"),
        2,
    ),
    TriviaQuestion(
        "trv-17",
        "Sports",
        "In cricket, what is a score of 0 runs by a batter called?",
        ("Goose", "Duck", "Maiden", "Yorker"),
        1,
    ),
    TriviaQuestion(
        "trv-18",
        "Science",
        "Which gas makes up roughly 78% of Earth's atmosphere?",
        ("Oxygen", "Carbon Dioxide", "Nitrogen", "Argon"),
        2,
    ),
    TriviaQuestion(
        "trv-19",
        "Pop Culture",
        "Who painted 'The Starry Night'?",
        ("Claude Monet", "Pablo Picasso", "Vincent van Gogh", "Salvador Dali"),
        2,
    ),
    TriviaQuestion(
        "trv-20",
        "General",
        "How many sides does a dodecagon have?",
        ("10", "12", "14", "20"),
        1,
    ),
    TriviaQuestion(
        "trv-21",
        "Geography",
        "Which is the smallest independent country in the world by area?",
        ("Monaco", "San Marino", "Liechtenstein", "Vatican City"),
        3,
    ),
    TriviaQuestion(
        "trv-22",
        "Tech",
        "In Git, which command downloads remote commits without merging them?",
        ("git pull", "git fetch", "git clone", "git rebase"),
        1,
    ),
    TriviaQuestion(
        "trv-23",
        "Science",
        "At what temperature are Celsius and Fahrenheit equal?",
        ("0", "-32", "-40", "-273"),
        2,
    ),
    TriviaQuestion(
        "trv-24",
        "Sports",
        "How many rings appear on the Olympic flag?",
        ("4", "5", "6", "7"),
        1,
    ),
    TriviaQuestion(
        "trv-25",
        "General",
        "Which chess piece can only move diagonally?",
        ("Rook", "Knight", "Bishop", "Queen"),
        2,
    ),
    TriviaQuestion(
        "trv-26",
        "Geography",
        "Which ocean is the deepest on Earth?",
        ("Atlantic", "Indian", "Pacific", "Southern"),
        2,
    ),
    TriviaQuestion(
        "trv-27",
        "Science",
        "Which organ in the human body produces insulin?",
        ("Liver", "Pancreas", "Kidney", "Spleen"),
        1,
    ),
    TriviaQuestion(
        "trv-28",
        "Tech",
        "What does 'SQL' stand for?",
        (
            "Simple Query Language",
            "Structured Query Language",
            "Sequential Query Logic",
            "System Query Layer",
        ),
        1,
    ),
    TriviaQuestion(
        "trv-29",
        "Pop Culture",
        "In 'The Matrix', which pill does Neo take to learn the truth?",
        ("Blue pill", "Red pill", "Green pill", "White pill"),
        1,
    ),
    TriviaQuestion(
        "trv-30",
        "General",
        "Which country is the birthplace of the game of chess (Chaturanga)?",
        ("Persia", "China", "India", "Egypt"),
        2,
    ),
)
