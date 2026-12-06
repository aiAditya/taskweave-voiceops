import re

from app.domain.order_codes import without_order_references
from app.domain.voice_language import ascii_digits, is_regional_report, regional_delivery_quantity


_WORD_VALUES = dict(zip(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(),
    range(21),
))
_TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
_ONES_PATTERN = "|".join(word for word, value in _WORD_VALUES.items() if 0 < value < 10)
_TENS_PATTERN = rf"(?:{'|'.join(_TENS)})(?:[ -](?:{_ONES_PATTERN}))?"
_NUMBER = rf"(?<![\w.])(-?[0-9]+(?:\.[0-9]+)?|{_TENS_PATTERN}|{'|'.join(_WORD_VALUES)})\b"
_UNITS = r"(?:\s+(?:thermal\s+)?(?:pallets?|containers?|boxes|box|units?|packages?|items?|crates?))?"
_ACTION = r"(?:delivered|accepted|received|arrived|got)"
_ACTION_IN_CLAUSE = re.compile(rf"\b{_ACTION}\b", re.I)
_DELIVERED = (
    re.compile(rf"\b{_ACTION}\s+(?:only\s+|all\s+)?{_NUMBER}(?!\s*(?:%|damaged\b|missing\b|expected\b|remaining\b))", re.I),
    re.compile(rf"{_NUMBER}(?:\s+(?:of|out\s+of|/)\s*[0-9]+|\s*/\s*[0-9]+)?{_UNITS}\s+(?:(?:were|was)\s+)?(?:(?:successfully|actually)\s+)?(?:for\s+)?{_ACTION}\b(?!\s+(?:damaged|missing|refused)\b)", re.I),
    re.compile(rf"\b(?:delivered|accepted|received)\s+(?:quantity|qty)\s*[:=]?\s*{_NUMBER}", re.I),
    re.compile(rf"^\s*(?:correction\s*:\s*)?(?:only\s+)?{_NUMBER}\s+(?:thermal\s+)?(?:pallets?|containers?|boxes|box|units?|packages?|items?|crates?)\s*[.!]?\s*$", re.I),
)
_BARE_RATIO = re.compile(rf"{_NUMBER}\s*/\s*[0-9]+", re.I)
_RANGE = re.compile(rf"{_NUMBER}\s*(?:to\b|or\b)\s*{_NUMBER}|\b[0-9]+\s*[-\u2013]\s*[0-9]+", re.I)
_UNCERTAIN = re.compile(r"\b(?:about|around|roughly|approximately|maybe|between|at\s+least|at\s+most|not|hundred|thousand|million|billion|dozen|half|point|minus|negative)\b", re.I)
_ROLE = r"(?:expected|damaged|broken|missing|remaining|short|refused|ordered|rejected)"
_OTHER_ROLE = re.compile(rf"\b{_ROLE}\b", re.I)
_ROLE_BEFORE_NUMBER = re.compile(rf"\b{_ROLE}\s*[:=]?\s*$", re.I)
_QUANTIFIED_OTHER_ROLE = re.compile(rf"\b{_ROLE}\s*[:=]?\s*{_NUMBER}|{_NUMBER}{_UNITS}\s+{_ROLE}\b", re.I)
_NUMBER_WITH_UNIT = re.compile(rf"{_NUMBER}\s+(?:thermal\s+)?(?:pallets?|containers?|boxes|box|units?|packages?|items?|crates?)\b", re.I)


def reported_delivery_quantity(text: str, *, clarification: bool = False) -> tuple[int | None, bool]:
    regional = is_regional_report(text)
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", without_order_references(ascii_digits(text)))
    if regional:
        count, ambiguous = regional_delivery_quantity(text)
        if count is not None or ambiguous:
            return count, ambiguous
    quantities: set[int] = set()
    for clause in re.split(r"[,;!?]|(?<!\d)\.|\.(?!\d)|\n", text):
        matches = [
            match for pattern in _DELIVERED for match in pattern.finditer(clause)
            if not _ROLE_BEFORE_NUMBER.search(clause[:match.start(1)])
        ]
        if not matches:
            # A ratio alone does not say what its numerator measures.
            if _BARE_RATIO.search(clause) or re.fullmatch(
                rf"\s*:?\s*{_NUMBER}(?:\s+(?:and|or)\s+{_NUMBER})*\s*", clause, re.I
            ):
                return None, True
            if _NUMBER_WITH_UNIT.search(clause) and not _OTHER_ROLE.search(clause):
                # The known full-delivery idiom reports a delivered count.
                if re.search(r"\bdelivered\s+in\s+full\b", text, re.I):
                    matches = list(_NUMBER_WITH_UNIT.finditer(clause))
                else:
                    return None, True
        if (_ACTION_IN_CLAUSE.search(clause) or matches) and (
            _RANGE.search(clause) or _UNCERTAIN.search(clause) or "%" in clause
        ):
            return None, True
        for match in matches:
            value = match.group(1).lower()
            if "." in value:
                return None, True
            first, _, second = value.replace("-", " ", 1).partition(" ")
            if first in _TENS:
                quantities.add(_TENS[first] + _WORD_VALUES.get(second, 0))
            elif value in _WORD_VALUES:
                quantities.add(_WORD_VALUES[value])
            else:
                quantities.add(int(value))
    if not quantities and not clarification and _QUANTIFIED_OTHER_ROLE.search(text):
        return None, True
    if len(quantities) > 1:
        return None, True
    return next(iter(quantities), None), False
