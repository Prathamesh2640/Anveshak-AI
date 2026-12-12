"""Personal identifiers are taken out of a query before it is stored, searched or sent to a model."""

import re

from anveshak.core.guard.sanitize import plain

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_HANDLE = re.compile(r"(?<![\w@])[\w.-]{2,}@[A-Za-z]{2,}(?![A-Za-z])")  # a payment address such as name@bank
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])", re.IGNORECASE)
# ten or more digits, however they are spaced, dotted, dashed or bracketed
_DIGITS = re.compile(r"(?<!\d)\+?\(?\d(?:[\s.\-\u2013\u2014()]{0,3}\d){9,}(?!\d)")
_SPLIT_MOBILE = re.compile(r"(?<!\d)[6-9]\d{4}[/_]\d{5}(?!\d)")
# "500000 - 800000" is a salary range in a search, not an account number
_RANGE = re.compile(r"\d{2,6}000\s*[-\u2013\u2014]\s*\d{2,6}000")
_MOBILE = re.compile(r"(?:91|0)?[6-9]\d{9}")


def _number(match: re.Match[str]) -> str:
    if _RANGE.fullmatch(match[0]):
        return match[0]
    digits = "".join(str(int(char)) for char in match[0] if char.isdigit())  # int reads Devanagari digits too
    if _MOBILE.fullmatch(digits):
        return "[phone]"
    if len(digits) >= 12:
        return "[number]"
    # a mobile number with another digit run beside it: losing the neighbour is the cheaper mistake
    return "[phone]" if _MOBILE.search(digits) else match[0]


def _once(text: str) -> str:
    text = _HANDLE.sub("[id]", _EMAIL.sub("[email]", text))
    text = _SPLIT_MOBILE.sub("[phone]", _PAN.sub("[id]", text))
    return _DIGITS.sub(_number, text)


def scrub(text: str) -> str:
    text = plain(text)  # full-width signs and invisible characters must not hide an identifier
    while (cleaned := _once(text)) != text:  # taking one identifier out can uncover the next
        text = cleaned
    return text
