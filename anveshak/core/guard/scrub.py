"""Personal identifiers are taken out of a query before it is stored, searched or sent to a model."""

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])", re.IGNORECASE)
_DIGITS = re.compile(r"(?<!\d)\+?\d(?:[ -]?\d){9,}(?!\d)")  # ten or more digits, spaced or dashed
_MOBILE = re.compile(r"(?:91|0)?[6-9]\d{9}")


def _number(match: re.Match[str]) -> str:
    digits = "".join(str(int(char)) for char in match[0] if char.isdigit())  # int reads Devanagari digits too
    if _MOBILE.fullmatch(digits):
        return "[phone]"
    return "[number]" if len(digits) >= 12 else match[0]


def scrub(text: str) -> str:
    return _DIGITS.sub(_number, _PAN.sub("[id]", _EMAIL.sub("[email]", text)))
