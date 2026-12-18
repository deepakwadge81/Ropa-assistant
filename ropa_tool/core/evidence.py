"""Keyword evidence: word-bounded matching (English and Devanagari), negation and 'proposed' detection,
snippet masking so phone / Aadhaar numbers never leave the source document."""
from __future__ import annotations

import re
from functools import lru_cache

from .model import Doc, Hit

NEGATION_EN = ["not", "no", "never", "shall not", "will not", "without", "neither", "nor", "cannot", "can't", "won't"]
NEGATION_HI = ["नहीं", "न", "बिना"]
PROPOSED = ["will be", "proposed", "planned", "to be developed", "shall be developed", "would be", "is being developed",
            "किया जाएगा", "प्रस्तावित"]
NEG_WINDOW = 60   # characters before the hit, within the same sentence
PROP_WINDOW = 80

PHONE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
AADHAAR = re.compile(r"(?<!\d)\d{4}\s?\d{4}\s?\d{4}(?!\d)")
EMAILRE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def mask(text: str) -> str:
    text = PHONE.sub("[phone]", text)
    text = AADHAAR.sub("[ID number]", text)
    return text


# Devanagari letters, signs and digits – but not the danda punctuation (। ॥), which ends a sentence.
DEV_LETTERS = "\u0900-\u0963\u0966-\u097F"


def is_devanagari(s: str) -> bool:
    return any("\u0900" <= ch <= "\u097F" for ch in s)


@lru_cache(maxsize=4096)
def pattern(term: str) -> re.Pattern:
    t = term.strip()
    esc = re.escape(t).replace(r"\ ", r"\s+")
    if is_devanagari(t):
        # Devanagari has combining marks, so \b is unreliable: bound by space, punctuation or text edge.
        return re.compile(rf"(?<![{DEV_LETTERS}]){esc}(?![{DEV_LETTERS}])")
    # Short all-caps acronyms (WHO, MoU) are matched case-sensitively to avoid 'who' / 'mou'.
    if t.isupper() and len(t) <= 5:
        return re.compile(rf"(?<![A-Za-z]){esc}(?![A-Za-z])")
    return re.compile(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])", re.IGNORECASE)


def _sentence_before(text: str, start: int, window: int) -> str:
    seg = text[max(0, start - window):start]
    cut = max(seg.rfind("."), seg.rfind("\n\n"), seg.rfind(";"), seg.rfind("।"), seg.rfind("?"), seg.rfind("!"))
    return seg[cut + 1:] if cut >= 0 else seg


def negated(text: str, start: int) -> bool:
    before = _sentence_before(text, start, NEG_WINDOW).lower()
    for n in NEGATION_EN:
        if re.search(rf"(?<![a-z']){re.escape(n)}(?![a-z'])", before):
            return True
    return any(n in before for n in NEGATION_HI)


def proposed(text: str, start: int, end: int) -> bool:
    seg = text[max(0, start - PROP_WINDOW):min(len(text), end + PROP_WINDOW)].lower()
    return any(p in seg for p in PROPOSED)


def snippet(text: str, start: int, end: int, width: int = 120) -> str:
    a, b = max(0, start - width), min(len(text), end + width)
    s = text[a:b].replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return ("…" if a > 0 else "") + mask(s) + ("…" if b < len(text) else "")


def find(doc: Doc, terms: list[str], key: str, category: str, limit: int = 5) -> list[Hit]:
    """Find up to `limit` hits of any of the terms in a document."""
    hits: list[Hit] = []
    for page in doc.pages:
        if not page.text:
            continue
        for t in terms:
            if not t or len(t) < 2:
                continue
            for m in pattern(t).finditer(page.text):
                hits.append(Hit(key=key, category=category, doc=doc.name, page=page.label,
                                snippet=snippet(page.text, m.start(), m.end()),
                                negated=negated(page.text, m.start()),
                                proposed=proposed(page.text, m.start(), m.end())))
                if len(hits) >= limit:
                    return hits
    return hits


def count(doc: Doc, terms: list[str], first_page_weight: float = 2.0) -> float:
    score = 0.0
    for i, page in enumerate(doc.pages):
        w = first_page_weight if i == 0 else 1.0
        for t in terms:
            if t and len(t) >= 2:
                n = len(pattern(t).findall(page.text or ""))
                score += min(n, 3) * w
    return score


def live_pii_density(doc: Doc) -> int:
    return sum(len(PHONE.findall(p.text or "")) + len(AADHAAR.findall(p.text or "")) for p in doc.pages)
