import re

from app.domain.voice_language import ascii_digits, canonical_order_text


_ORDER_PREFIX = r"\b(?:ord(?:\s*[-_:#]\s*|\s+|(?=\d))|order\b(?:\s+(?:number|id)\b[\s:#_-]*|\s*[:#]+\s*|\s+(?=\d)))"
_ORDER_REFERENCE = _ORDER_PREFIX + r"([A-Z0-9][A-Z0-9_-]*)?"
_ORDER_TEXT_RE = re.compile(_ORDER_REFERENCE, re.IGNORECASE)
_ORDER_NUMBER_RE = re.compile(r"[0-9]{3,6}")
_BARE_DIGITS_RE = re.compile(r"\s*#?([0-9]{3,6})\s*")
_SUPERSEDED_ORDER_RE = re.compile(
    rf"(?:\bnot\s+|\binstead\s+of\s+)(?:{_ORDER_REFERENCE})"
    rf"|\bfrom\s+(?:{_ORDER_REFERENCE})(?=\s+to\b)",
    re.IGNORECASE,
)


def normalize_order_code(raw: str | None) -> str | None:
    if not raw:
        return None
    bare = _BARE_DIGITS_RE.fullmatch(ascii_digits(raw))
    if bare:
        return f"ORD-{bare.group(1)}"
    codes, malformed = order_references(raw)
    return codes[0] if len(codes) == 1 and not malformed else None


def order_references(text: str, *, clarification: bool = False) -> tuple[list[str], bool]:
    text, malformed = canonical_order_text(text)
    if clarification:
        text = _SUPERSEDED_ORDER_RE.sub(" ", text)
    codes: list[str] = []
    for match in _ORDER_TEXT_RE.finditer(text):
        value = re.sub(r"^ord[-_]?", "", match.group(1) or "", flags=re.IGNORECASE)
        if not _ORDER_NUMBER_RE.fullmatch(value) or re.match(r"\.[0-9]", text[match.end():]):
            malformed = True
            continue
        code = f"ORD-{value}"
        if code not in codes:
            codes.append(code)
    return codes, malformed


def extract_order_codes_from_text(text: str) -> list[str]:
    return order_references(text)[0]



def without_order_references(text: str) -> str:
    return _ORDER_TEXT_RE.sub(" ", canonical_order_text(text)[0])
