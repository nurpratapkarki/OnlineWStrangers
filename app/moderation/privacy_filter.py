from __future__ import annotations

import html
import ipaddress
import re
import unicodedata
from urllib.parse import unquote

from .filtering import _HOMOGLYPHS

_NUMBER_WORDS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "2",
    "thirty": "3",
    "forty": "4",
    "fifty": "5",
    "sixty": "6",
    "seventy": "7",
    "eighty": "8",
    "ninety": "9",
    # Romanized Nepali
    "sunya": "0",
    "shunya": "0",
    "ek": "1",
    "dui": "2",
    "tin": "3",
    "char": "4",
    "panch": "5",
    "paanch": "5",
    "pach": "5",
    "chha": "6",
    "saat": "7",
    "aath": "8",
    "nau": "9",
    # Devanagari
    "शून्य": "0",
    "सुन्य": "0",
    "एक": "1",
    "दुई": "2",
    "दुइ": "2",
    "तीन": "3",
    "तिन": "3",
    "चार": "4",
    "पाँच": "5",
    "पाच": "5",
    "छ": "6",
    "सात": "7",
    "आठ": "8",
    "नौ": "9",
}
_NUMBER_WORD_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(word) for word in sorted(_NUMBER_WORDS, key=len, reverse=True))
    + r")(?!\w)",
    re.IGNORECASE,
)
_SEPARATED_LETTERS = re.compile(
    r"(?<![a-z0-9])(?:[a-z][\W_]+){2,}[a-z](?![a-z0-9])",
    re.IGNORECASE,
)
_SPACED_SCHEME = re.compile(
    r"(?<!\w)h[\W_]*t[\W_]*t[\W_]*p[\W_]*(s?)[\W_]*:[\W_]*/[\W_]*/",
    re.IGNORECASE,
)
_SPOKEN_SCHEME = re.compile(
    r"\b(https?)\s*(?::|colon)\s*(?:/|slash)\s*(?:/|slash)(?!\w)",
    re.IGNORECASE,
)
_HXXP_SCHEME = re.compile(r"\bhxxp(s?)\b", re.IGNORECASE)
_COMMON_TLDS = (
    "com|org|net|edu|gov|mil|int|info|biz|name|pro|xyz|online|site|app|"
    "dev|io|me|co|ai|gg|tv|ly|uk|np|in|us|ca|au|de|fr|jp|blog|shop|"
    "store|website|world|link|click|cloud|tech|museum|travel|company|"
    "cc|ru|cn|tk|ml|ga|cf|gq|top|live|vip|icu|club|ws|eu|pk|bd|lk|bt|"
    "asia|sg|ph|fun|page|space|chat|news|email"
)
_OBFUSCATED_DOT_WORD = re.compile(
    r"(?<=\w)\s+(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\bdot\b)"
    r"\s+(?=(?:" + _COMMON_TLDS + r")(?![\w-]))",
    re.IGNORECASE,
)
_OBFUSCATED_DOT_SYMBOL = re.compile(
    r"(?<=\w)\s*(?:\[\s*\.\s*\]|\(\s*\.\s*\)|\{\s*\.\s*\})\s*(?=\w)"
)
_EMAIL_AT_WORD = re.compile(
    r"(?<=\w)\s+(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|\bat\b)\s+(?=\w)",
    re.IGNORECASE,
)
_EMAIL_PATTERN = re.compile(
    r"(?<![\w.+-])[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})(?![\w-])",
    re.IGNORECASE,
)
# Only real-looking extensions count as a web address, so "hello.how" or
# "ok.so" typed without a space is not treated as a link.
_DOMAIN_PATTERN = re.compile(
    r"(?<![\w@.-])(?:[\w-]+\.)+"
    r"(?:" + _COMMON_TLDS + r"|xn--[a-z0-9-]{2,59})"
    r"(?::\d{1,5})?(?:[/?#][^\s]*)?(?![\w-])",
    re.IGNORECASE,
)
_SCHEME_PATTERN = re.compile(
    r"\b(?:https?|ftp|file|mailto|tel|sms|tg|discord|whatsapp|signal|viber)"
    r"\s*:\s*(?://|[a-z0-9+])",
    re.IGNORECASE,
)
_HANDLE_PATTERN = re.compile(r"(?<![\w.+-])@[a-z0-9_][\w.-]{1,30}\b", re.IGNORECASE)
_SOCIAL_NAMES = (
    "instagram|insta|telegram|whatsapp|snapchat|snap|viber|signal|"
    "discord|tiktok|twitter|facebook|threads|reddit"
)
_SOCIAL_HANDLE_PATTERN = re.compile(
    # "instagram username rahul", "snap id: rahul"
    r"\b(?:" + _SOCIAL_NAMES + r")\s+(?:username|user|handle|id)\s*"
    r"(?::|=|\bis\b)?\s*@?[\w.-]{3,32}\b"
    # "snap: rahul123", "ig=rahul123"
    r"|\b(?:" + _SOCIAL_NAMES + r"|ig|tg|fb|sc|wa)\s*(?::|=)\s*@?[\w.-]{3,32}\b"
    # "my insta is rahul_123"
    r"|\bmy\s+(?:" + _SOCIAL_NAMES + r")\s+(?:\w+\s+)?is\s+@?[\w.-]{3,32}\b",
    re.IGNORECASE,
)
_PHONE_PATTERN = re.compile(r"(?<!\w)\+?\d(?:[\W_]{0,6}\d){6,18}(?!\w)")
_IPV4_PATTERN = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])")
_IPV6_PATTERN = re.compile(r"(?<![\w:])(?:[a-f0-9]{0,4}:){2,}[a-f0-9:]{2,}(?![\w:])", re.IGNORECASE)
# Real coordinates have decimals, so "8/10" or "1, 2" no longer match.
_COORDINATE_PATTERN = re.compile(
    r"(?<!\w)[+-]?(?:90|[0-8]?\d)\.\d{3,}\s*[,;/]\s*"
    r"[+-]?(?:180|1[0-7]\d|\d{1,2})\.\d{3,}(?!\w)"
)
_ADDRESS_PATTERN = re.compile(
    r"\b\d{1,6}[a-z]?\s+(?:(?:apt|apartment|suite|unit|flat)\s+[a-z0-9-]+\s+)?"
    r"[a-z0-9][a-z0-9.'-]*(?:\s+[a-z0-9][a-z0-9.'-]*){0,4}\s+"
    r"(?:street|st\.?|road|rd\.?|avenue|ave\.?|boulevard|blvd\.?|"
    r"lane|ln\.?|drive|dr\.?|court|ct\.?|"
    r"marg|chowk|tole|galli|gali|sadak)\b",
    re.IGNORECASE,
)
_POSTAL_CODE_PATTERN = re.compile(
    r"\b(?:zip|postal\s+code|post\s+code|postcode)\s*(?::|=|\bis\b|#)?\s*\d{4,10}\b",
    re.IGNORECASE,
)
# Your fix: skips past "is" and never mistakes "number", "no" or "id" for the
# identifier itself, so "my card number is 12345" is caught.
_IDENTIFIER_PATTERN = re.compile(
    r"\b(?:passport|national\s+(?:id|identity)|citizenship|social\s+security|"
    r"ssn|driver'?s?\s+license|license|bank\s+account|account|card|routing)"
    r"(?:\s+(?:number|no\.?|id))?\s*(?::|=|#|\bis\b|\s+)\s*"
    r"(?!number\b|no\.?\b|id\b)([a-z0-9][a-z0-9-]{3,24})\b",
    re.IGNORECASE,
)
_CREDENTIAL_PATTERN = re.compile(
    r"\b(?:password|passcode|passphrase|api[\s_-]?key|access[\s_-]?token|"
    r"secret[\s_-]?key|private[\s_-]?key)\b\s*(?::|=|\bis\b)\s*[^\s,;]{4,}",
    re.IGNORECASE,
)

# A dot is only glued to its neighbours when there is a space BEFORE it
# ("google . com", "google .com"). A normal sentence end ("Hello. How") is
# left alone.
_SPACED_DOT = re.compile(r"(?<=\w)\s+\.\s*(?=\w)")


def _decode_and_normalize(text: str) -> str:
    normalized = text
    for _ in range(3):
        decoded = unquote(html.unescape(normalized))
        normalized = unicodedata.normalize("NFKC", decoded).casefold().translate(_HOMOGLYPHS)
        normalized = "".join(char for char in normalized if unicodedata.category(char) != "Cf")
        normalized = normalized.replace("。", ".").replace("｡", ".")
        if decoded == normalized:
            break
    return normalized


def _normalize_links(text: str) -> str:
    normalized = _SEPARATED_LETTERS.sub(lambda match: re.sub(r"[\W_]+", "", match.group()), text)
    normalized = _SPACED_SCHEME.sub(
        lambda match: "https://" if match.group(1) else "http://",
        normalized,
    )
    normalized = _SPOKEN_SCHEME.sub(r"\1://", normalized)
    normalized = _HXXP_SCHEME.sub(lambda match: "https" if match.group(1) else "http", normalized)
    normalized = _OBFUSCATED_DOT_SYMBOL.sub(".", normalized)
    normalized = _OBFUSCATED_DOT_WORD.sub(".", normalized)
    return _SPACED_DOT.sub(".", normalized)


def _normalize_email(text: str) -> str:
    normalized = _SEPARATED_LETTERS.sub(lambda match: re.sub(r"[\W_]+", "", match.group()), text)
    normalized = _EMAIL_AT_WORD.sub("@", normalized)
    normalized = _OBFUSCATED_DOT_SYMBOL.sub(".", normalized)
    normalized = _OBFUSCATED_DOT_WORD.sub(".", normalized)
    return _SPACED_DOT.sub(".", normalized)


def _normalize_phone_digits(text: str) -> str:
    normalized_digits = "".join(
        str(unicodedata.digit(char)) if char.isdigit() else char for char in text
    )
    normalized_digits = _SEPARATED_LETTERS.sub(
        lambda match: re.sub(r"[\W_]+", "", match.group()), normalized_digits
    )
    normalized_digits = re.sub(r"\b(?:dot|point)\b", " ", normalized_digits)
    normalized_digits = _NUMBER_WORD_PATTERN.sub(
        lambda match: _NUMBER_WORDS[match.group().casefold()],
        normalized_digits,
    )
    # Only treat "oh" as zero when it sits inside a numeric sequence, so
    # conversational openings like "Oh, 123456" are not flagged as phone numbers.
    return re.sub(
        r"(?<=\d)(?:[ \t-]+)oh(?=(?:[ \t-]+\d))",
        lambda match: match.group().replace("oh", "0"),
        normalized_digits,
        flags=re.IGNORECASE,
    )


def _contains_ip_address(text: str) -> bool:
    for match in _IPV4_PATTERN.finditer(text):
        try:
            ipaddress.ip_address(match.group())
        except ValueError:
            continue
        return True

    for match in _IPV6_PATTERN.finditer(text):
        try:
            ipaddress.ip_address(match.group().strip("[](),.;"))
        except ValueError:
            continue
        return True
    return False


def contains_sensitive_content(text: str) -> bool:
    """Best-effort detection for links and structured personal identifiers.

    The input is examined in memory only. This function never stores or returns
    the message content.
    """

    normalized = _decode_and_normalize(text)
    link_text = _normalize_links(normalized)
    email_text = _normalize_email(normalized)

    if (
        _SCHEME_PATTERN.search(link_text)
        or _DOMAIN_PATTERN.search(link_text)
        or _EMAIL_PATTERN.search(email_text)
        or _HANDLE_PATTERN.search(normalized)
        or _SOCIAL_HANDLE_PATTERN.search(normalized)
        or _contains_ip_address(normalized)
        or _COORDINATE_PATTERN.search(normalized)
        or _ADDRESS_PATTERN.search(normalized)
        or _POSTAL_CODE_PATTERN.search(normalized)
        or _CREDENTIAL_PATTERN.search(normalized)
    ):
        return True

    if any(
        match.group(1) and any(char.isdigit() for char in match.group(1))
        for match in _IDENTIFIER_PATTERN.finditer(normalized)
    ):
        return True

    phone_text = _normalize_phone_digits(normalized)
    return _PHONE_PATTERN.search(phone_text) is not None
