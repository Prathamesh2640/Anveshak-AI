"""Personal identifiers are taken out of a query before it is stored, searched or sent to a model."""

import re

from anveshak.core.guard.sanitize import plain

_PASSES = 5  # a real request settles in two or three
# both start only where a run starts and give none of it back: a long run costs time in proportion to its length
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]++@[\w-]+(?:\.[\w-]+)+")
_HANDLE = re.compile(
    r"(?<![\w@.-])[\w.-]{2,}+@[A-Za-z]{2,}(?![A-Za-z])"
)  # a payment address such as name@bank
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])", re.IGNORECASE)
# ten or more digits, however they are spaced, dotted, dashed or bracketed
_DIGITS = re.compile(r"(?<!\d)\+?\(?\d(?:[\s.\-\u2013\u2014()]{0,3}\d){9,}(?!\d)")
# two decimals of three places or more, side by side: latitude and longitude as a map gives them
# ponytail: degrees-minutes-seconds and geohashes pass; the interface never asks a person to type a place
_PLACE = re.compile(
    r"(?<![\w.])[-+]?\d{1,3}\.\d{3,}(?:\s{0,2}°)?(?:\s{0,2}[NSns](?![A-Za-z]))?"
    r"(?:\s{0,3}[,;/]\s{0,3}|\s{1,3})"
    r"[-+]?\d{1,3}\.\d{3,}(?:\s{0,2}°)?(?:\s{0,2}[EWew](?![A-Za-z]))?(?![\d.]*\d)"
)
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
    text = _PLACE.sub("[location]", text)  # before the digit runs, which would call a place a number
    text = _SPLIT_MOBILE.sub("[phone]", _PAN.sub("[id]", text))
    return _DIGITS.sub(_number, text)


def scrub(text: str) -> str:
    text = plain(text)  # full-width signs and invisible characters must not hide an identifier
    for _ in range(_PASSES):  # taking one identifier out can uncover the next
        cleaned = _once(text)
        if cleaned == text:
            return text
        text = cleaned
    # only a text built to be slow goes on changing: none of it is kept, rather than a pass for every link
    return "[removed]"


def scrub_cut(text: str, limit: int) -> str:
    """Scrubbed whole and again once cut: either alone can leave an identifier standing."""
    return scrub(scrub(text)[:limit])[:limit].strip()
