"""Conservative number and delivery cues for original-language reports."""

import re
import unicodedata

# Small operational vocabulary. Unknown speech is left for clarification.
_NUMBER_GROUPS = {
    0: "zero shunya sunya शून्य ज़ीरो जीरो ಸೊನ್ನೆ ಶೂನ್ಯ సున్నా శూన్యం",
    1: "one ek एक ಒಂದು ఒక ఒకటి",
    2: "two do don eradu rendu दो दोन ಎರಡು రెండు",
    3: "three teen tin mooru moodu तीन ಮೂರು మూడు",
    4: "four char chaar naalku nalugu चार ನಾಲ್ಕು నాలుగు",
    5: "five paanch panch aidu ayidu पाँच पांच पाच ಐದು ఐదు",
    6: "six chhe saha aaru छह सहा ಆರು ఆరు",
    7: "seven saat yelu edu सात ಏಳು ఏడు",
    8: "eight aath entu enimidi आठ ಎಂಟು ఎనిమిది",
    9: "nine nau nauv ombattu tommidi नौ नऊ ಒಂಬತ್ತು తొమ్మిది",
    10: "ten das daha hattu padi दस दहा ಹತ್ತು పది",
    11: "eleven gyarah अकरा ग्यारह ಹನ್ನೊಂದು పదకొండు",
    12: "twelve barah बारह बारा ಹನ್ನೆರಡು పన్నెండు",
    13: "thirteen terah तेरह तेरा ಹದಿಮೂರು పదమూడు",
    14: "fourteen chaudah चौदह चौदा ಹದಿನಾಲ್ಕು పద్నాలుగు",
    15: "fifteen pandrah पंद्रह पंधरा ಹದಿನೈದು పదిహేను",
    16: "sixteen solah सोलह सोळा ಹದಿನಾರು పదహారు",
    17: "seventeen satrah सत्रह सतरा ಹದಿನೇಳು పదిహేడు",
    18: "eighteen atharah अठारह अठरा ಹದಿನೆಂಟು పద్దెనిమిది",
    19: "nineteen unnees उन्नीस एकोणीस ಹತ್ತೊಂಬತ್ತು పంతొమ్మిది",
    20: "twenty bees वीस बीस ಇಪ್ಪತ್ತು ఇరవై",
    24: "chaubis चौबीस चोवीस ಇಪ್ಪತ್ತನಾಲ್ಕು ఇరవైనాలుగు",
    42: "bayalees बयालीस बेचाळीस ನಲವತ್ತೆರಡು నలభైరెండు",
    43: "तैंतालीस त्रेचाळीस ನಲವತ್ತಮೂರು నలభైమూడు",
    44: "चवालीस चव्वेचाळीस ನಲವತ್ತನಾಲ್ಕು నలభైనాలుగు",
    45: "पैंतालीस पंचेचाळीस ನಲವತ್ತೈದು నలభైఐదు",
    50: "fifty pachaas पचास पन्नास ಐವತ್ತು యాభై",
}

_NUMBERS = {word: value for value, words in _NUMBER_GROUPS.items() for word in words.split()}
_THOUSAND = r"(?:thousand|hazaar|hazar|हज़ार|हजार|ಸಾವಿರ|వెయ్యి)"
_WORDS = "|".join(map(re.escape, sorted(_NUMBERS, key=len, reverse=True)))
_DIGIT_WORDS = "|".join(map(re.escape, sorted(
    (word for word, value in _NUMBERS.items() if value < 10), key=len, reverse=True
)))
# Indic vowel signs and combining marks extend words; punctuation such as danda does not.
_WORD_CHARS = r"\wऺ-ॏ॑-ॗॢ-ॣఀ-ఄ఼-ౖಁ-ಃ಼-ೖ"
_SPOKEN_ID = (
    rf"(?:[0-9]+|(?:{_DIGIT_WORDS})(?:[ -]+(?:{_DIGIT_WORDS})){{2,5}}"
    rf"|(?:{_DIGIT_WORDS})\s+{_THOUSAND}(?:\s+(?:{_WORDS}))?)"
)
_ORDER_CUE = r"(?:ord|order|ऑर्डर|आर्डर|ಆರ್ಡರ್|ఆర్డర్)"
_ORDER_START = rf"(?<![{_WORD_CHARS}]){_ORDER_CUE}(?=[\s#:_-]|\d|$)"
_ORDER_LABEL = r"(?:number|id|नंबर|नम्बर|क्रमांक|संख्या|ಸಂಖ್ಯೆ|ನಂಬರ್|సంఖ్య|నంబర్)"
_SPOKEN_ORDER = re.compile(
    rf"{_ORDER_START}\s*(?:{_ORDER_LABEL}\s*)?[:#_-]*\s*({_SPOKEN_ID})(?![{_WORD_CHARS}])",
    re.IGNORECASE,
)
_SCRIPT = re.compile(r"[\u0900-\u097f\u0c00-\u0c7f\u0c80-\u0cff]")
_CODE_MIXED = re.compile(
    r"\b(?:mein\s+se|me\s+se|ho\s+ga(?:ye|ya|yi)|kiye|kiya|diye|baaki|baki|"
    r"pahunch(?:e|a)|kal\s+|(?:ko\s+)?notify\s+kar(?:o|na|na hai))\b",
    re.IGNORECASE,
)
_AMBIGUOUS_ORDER = re.compile(r"^\s*(?:(?:या|ಅಥವಾ|లేదా|ya|or)\s+|/\s*)", re.IGNORECASE)
_COUNT = rf"(?<![{_WORD_CHARS}.])(-?[0-9]+(?:\.[0-9]+)?|{_WORDS})(?![{_WORD_CHARS}]|\.[0-9])"
_UNITS = (
    r"(?:\s+(?:thermal\s+)?(?:pallets?|containers?|boxes|box|units?|crates?|"
    r"पैलेट|पॅलेट|क्रेट|डिब्बे|पेट्या|ಬಾಕ್ಸ್|ಪೆಟ್ಟಿಗೆಗಳು|బాక్సులు|పెట్టెలు))?"
)
_ACTION = (
    r"(?:deliver(?:ed)?(?:\s+हो\s+गए|\s+ho\s+gaye)?|accepted|received|"
    r"डिलीवर(?:\s+हो\s+गए|\s+किए)?|पहुँच(?:\s+गए)?|पहुंच(?:\s+गए)?|"
    r"पोहोचले|पोहोचल्या|वितरित(?:\s+केले)?|ತಲುಪಿದವು|ವಿತರಿಸಲಾಗಿದೆ|ತಲುಪಿವೆ|"
    r"చేరాయి|అందాయి|డెలివరీ(?:\s+అయ్యాయి)?)"
)
_BEFORE = re.compile(rf"{_COUNT}{_UNITS}\s+(?:were\s+)?{_ACTION}(?![{_WORD_CHARS}])", re.I)
_AFTER = re.compile(rf"(?<![{_WORD_CHARS}]){_ACTION}\s+{_COUNT}", re.I)
_UNCERTAIN = re.compile(
    rf"{_COUNT}\s*(?:या|ಅಥವಾ|లేదా|ya|or|to|[-–])\s*{_COUNT}|"
    r"लगभग|करीब|अंदाजे|ಸುಮಾರು|సుమారు|\b(?:around|about|roughly)\b",
    re.I,
)
_NON_DELIVERED = re.compile(
    r"^\s*(?:damaged|missing|expected|remaining|खराब|बाकी|शिल्लक|ಹಾನಿ|ಉಳಿದ|దెబ్బ|మిగిలిన)",
    re.I,
)
_NON_DELIVERED_PREFIX = re.compile(
    r"(?:damaged|missing|expected|remaining|खराब|बाकी|शिल्लक|ಹಾನಿ|ಉಳಿದ|దెబ్బ|మిగిలిన)\s*$",
    re.I,
)


def ascii_digits(text: str) -> str:
    return "".join(str(unicodedata.decimal(char)) if char.isdecimal() else char for char in text)


def is_regional_report(text: str) -> bool:
    return bool(_SCRIPT.search(text) or _CODE_MIXED.search(text))


def canonical_order_text(text: str) -> tuple[str, bool]:
    """Replace only explicitly marked, recognizable order identifiers."""
    text = ascii_digits(text)
    ambiguous = False

    def replace(match: re.Match[str]) -> str:
        nonlocal ambiguous
        value = match[1].lower()
        tokens = re.split(r"[ -]+", value)
        if value.isdigit():
            code = value
        elif len(tokens) >= 2 and re.fullmatch(_THOUSAND, tokens[1], re.I):
            code = str(_NUMBERS[tokens[0]] * 1000 + (_NUMBERS[tokens[2]] if len(tokens) > 2 else 0))
        else:
            code = "".join(str(_NUMBERS[token]) for token in tokens)
        suffix = text[match.end():]
        separator = _AMBIGUOUS_ORDER.match(suffix)
        if separator and re.match(rf"{_SPOKEN_ID}(?![{_WORD_CHARS}])", suffix[separator.end():], re.I):
            ambiguous = True
        if re.match(r"\.[0-9]|[-_][A-Za-z0-9]", suffix):
            ambiguous = True
        return f"ORD-{code}"

    canonical = _SPOKEN_ORDER.sub(replace, text)
    # Unresolved native order labels, including labels with no value.
    if re.search(r"(?<![\wऀ-೿])(?:ऑर्डर|आर्डर|ಆರ್ಡರ್|ఆర్డర్)(?=[\s#:_-]|$)", canonical):
        ambiguous = True
    return canonical, ambiguous


def regional_delivery_quantity(text: str) -> tuple[int | None, bool]:
    text = ascii_digits(text)
    counts: set[int] = set()
    for clause in re.split(r"[,;!?।\n]|(?<!\d)\.|\.(?!\d)", text):
        for pattern in (_BEFORE, _AFTER):
            for match in pattern.finditer(clause):
                if _NON_DELIVERED.match(clause[match.end():]) or _NON_DELIVERED_PREFIX.search(clause[:match.start()]):
                    continue
                value = match[1].lower()
                if "." in value or _UNCERTAIN.search(clause):
                    return None, True
                counts.add(_NUMBERS[value] if value in _NUMBERS else int(value))
    if len(counts) > 1:
        return None, True
    return next(iter(counts), None), False



_UNIT_GROUPS = {
    "pallets": "pallet pallets पैलेट पैलेट्स पॅलेट ಪ್ಯಾಲೆಟ್ ప్యాలెట్",
    "crates": "crate crates क्रेट ಕ್ರೇಟ್ క్రేట్",
    "boxes": "box boxes डिब्बे पेट्या ಬಾಕ್ಸ್ ಪೆಟ್ಟಿಗೆಗಳು బాక్సులు పెట్టెలు",
    "containers": "container containers कंटेनर ಕಂಟೇನರ್ కంటైనర్",
}
_UNIT_NAMES = {name: unit for unit, names in _UNIT_GROUPS.items() for name in names.split()}
_UNIT_WORDS = "|".join(map(re.escape, sorted(_UNIT_NAMES, key=len, reverse=True)))
_COUNT_WITH_UNIT = re.compile(
    rf"{_COUNT}(?:\s+(?:out\s+of|of)\s+[0-9]+|\s*/\s*[0-9]+)?"
    rf"\s+(?:thermal\s+)?({_UNIT_WORDS})(?![{_WORD_CHARS}])", re.I,
)
_ACTION_CUE = re.compile(rf"(?<![{_WORD_CHARS}]){_ACTION}(?![{_WORD_CHARS}])", re.I)
_SENTENCE_BOUNDARY = re.compile(r"[,;!?।\n]|(?<!\d)\.|\.(?!\d)")
_DAMAGE = re.compile(r"\bdamaged\b|खराब|ಹಾನಿ|దెబ్బతిన్న", re.I)
_GOOD = re.compile(r"\b(?:good condition|undamaged|no (?:signs of )?damage)\b|सही हालत|सुस्थितीत", re.I)
_REFUSED = re.compile(r"\b(?:shipment|delivery) (?:was )?refused\b", re.I)
_NEGATION = re.compile(r"\b(?:not|no|without)\b|नहीं|नाही|ಇಲ್ಲ|లేదు", re.I)


def reported_units(text: str, quantity: int) -> set[str]:
    units: set[str] = set()
    for clause in _SENTENCE_BOUNDARY.split(ascii_digits(text)):
        if not _ACTION_CUE.search(clause):
            continue
        for match in _COUNT_WITH_UNIT.finditer(clause):
            value = match[1].lower()
            if "." in value or _NON_DELIVERED_PREFIX.search(clause[:match.start()]):
                continue
            count = _NUMBERS[value] if value in _NUMBERS else int(value)
            if count == quantity and not _NON_DELIVERED.match(clause[match.end():]):
                units.add(_UNIT_NAMES[match[2].lower()])
    return units


def canonical_delivery_unit(unit: str) -> str:
    key = unit.lower().removeprefix("thermal ").strip()
    return _UNIT_NAMES.get(key, key)


def reported_condition(text: str) -> str | None:
    conditions: set[str] = set()
    for clause in _SENTENCE_BOUNDARY.split(text):
        if _REFUSED.search(clause) and not _NEGATION.search(clause):
            conditions.add("REFUSED")
        if _DAMAGE.search(clause) and not _NEGATION.search(clause):
            conditions.add("DAMAGED")
        if _GOOD.search(clause):
            conditions.add("GOOD")
    # A report can legitimately describe good and damaged items in the same shipment.
    if {"DAMAGED", "GOOD"} <= conditions:
        conditions.remove("GOOD")
    if len(conditions) > 1:
        return "AMBIGUOUS"
    return next(iter(conditions), None)
