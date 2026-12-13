"""Text, city and language normalisation."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_WS = re.compile(r"\s+")
_METRO = re.compile(r"\s+metropolitan area$", re.IGNORECASE)
_REGION = re.compile(r"\s*\([^()]*\)$")  # "Warszawa (Mazowieckie)" from Indeed

PL_STOP = {"i", "w", "z", "na", "się", "oraz", "dla", "jest", "do", "nie"}
EN_STOP = {"the", "and", "with", "for", "you", "we", "our", "to", "of", "in"}
DE_STOP = {"und", "der", "die", "das", "für", "mit", "wir", "sie", "ein", "eine", "im", "zu", "auf", "ist", "sich"}
NL_STOP = {"en", "de", "het", "van", "een", "voor", "met", "op", "wij", "je", "zijn", "ook", "naar", "bij", "aan"}
SV_STOP = {"och", "att", "som", "för", "med", "det", "ett", "vi", "du", "är", "på", "av", "till", "har", "hos"}
ET_STOP = {"ja", "on", "ning", "või", "kui", "oma", "meie", "sul", "töö", "kes", "mis", "kõik", "ka", "sind", "oled"}
_LANG_STOPS = (
    ("en", EN_STOP),
    ("pl", PL_STOP),
    ("de", DE_STOP),
    ("nl", NL_STOP),
    ("sv", SV_STOP),
    ("et", ET_STOP),
)

_GENDER = [
    re.compile(r"\(k/m\)", re.IGNORECASE),
    re.compile(r"\(m/k\)", re.IGNORECASE),
    re.compile(r"\(f/m/x\)", re.IGNORECASE),
    re.compile(r"\(m/f/d\)", re.IGNORECASE),
    re.compile(r"\(k/m/x\)", re.IGNORECASE),
    re.compile(r"\(m/w/d\)", re.IGNORECASE),
]
_LEGAL = [
    re.compile(r"\bsp\.?\s*z\s*o\.?\s*o\.?", re.IGNORECASE),
    re.compile(r"\bs\.a\.", re.IGNORECASE),
    re.compile(r"\bsp\.k\.", re.IGNORECASE),
    re.compile(r"\bsp\.\s*j\.", re.IGNORECASE),
    re.compile(r"\bgmbh\b", re.IGNORECASE),
    re.compile(r"\bb\.v\.?", re.IGNORECASE),
    re.compile(r"\bn\.v\.?", re.IGNORECASE),
    re.compile(r"\b(?:ab|ag|kg|ohg|oü|ou)\b", re.IGNORECASE),
    re.compile(r"\bltd\b", re.IGNORECASE),
    re.compile(r"\binc\b", re.IGNORECASE),
    re.compile(r"\bllc\b", re.IGNORECASE),
    re.compile(r"\.com\b", re.IGNORECASE),  # "Amazon.com" and "Amazon" are one employer
    re.compile(r"\b(?:poland|polska|germany|deutschland|netherlands|nederland|sweden|sverige|estonia|eesti)\b", re.IGNORECASE),
]


def collapse_ws(value: str | None) -> str:
    return _WS.sub(" ", (value or "").replace("\xa0", " ")).strip()


def normalize_city(city: str | None, aliases: dict[str, str]) -> str | None:
    """Strip a trailing ' Metropolitan Area' or '(region)', then apply an exact alias."""
    text = collapse_ws(city)
    if not text:
        return None
    text = _METRO.sub("", text).strip()
    text = _REGION.sub("", text).strip() or text
    lookup = {key.casefold(): value for key, value in aliases.items()}
    return lookup.get(text.casefold(), text)


_PERSIAN_CHARS = re.compile(r"[\u0600-\u06ff]")
_PERSIAN_NORM = str.maketrans({"ي": "ی", "ك": "ک", "ة": "ه", "ؤ": "و", "إ": "ا", "أ": "ا", "\u200c": " "})


def detect_language(text: str | None) -> str:
    """Pick the winning language (en, pl, de, nl, sv, et, fa) when clear."""
    raw = text or ""
    persian_count = len(_PERSIAN_CHARS.findall(raw))
    if persian_count >= 20 or (persian_count >= 6 and persian_count >= len(re.findall(r"[A-Za-z]", raw))):
        return "fa"
    words = re.findall(r"[^\W\d_]+", raw.casefold(), flags=re.UNICODE)
    if not words:
        return "other"
    counts = sorted(
        ((sum(1 for word in words if word in stops), code) for code, stops in _LANG_STOPS),
        reverse=True,
    )
    top_count, top_lang = counts[0]
    runner_up = counts[1][0]
    if top_count > 0 and top_count >= 2 * runner_up:
        return top_lang
    return "other"


def description_sha(text: str | None) -> str:
    normalised = collapse_ws(text)
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


def _strip_marks(value: str) -> str:
    # Unicode decomposition does not split ł, so map it by hand first.
    value = value.replace("ł", "l").replace("Ł", "L")
    decomposed = unicodedata.normalize("NFD", value)
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")


def norm_key_part(value: str | None) -> str:
    text = collapse_ws(value).translate(_PERSIAN_NORM).casefold()
    text = _strip_marks(text)
    for pattern in _GENDER:
        text = pattern.sub(" ", text)
    for pattern in _LEGAL:
        text = pattern.sub(" ", text)
    text = re.sub(r"[^a-z0-9\u0600-\u06ff\s]", " ", text)
    return collapse_ws(text)


def dedupe_key(company: str | None, title: str | None, city: str | None, country: str | None = None) -> str:
    """company|title (prefixed with country for non-PL roles). Boards such as justjoin.it publish
    one offer per city for the same role, so the city is part of the key only when the company is
    unknown; non-PL countries carry their ISO code so identical roles in different countries stay
    separate while Poland keys remain unchanged."""
    company_part = norm_key_part(company)
    parts = [company_part, norm_key_part(title)]
    if not company_part:
        parts.append(norm_key_part(city))
    code = (country or "").strip().upper()
    if code and code != "PL":
        return "|".join([code.lower(), *parts])
    return "|".join(parts)


def city_is_kept(city: str | None, target_cities: list[str], aliases: dict[str, str], keep_unknown: bool) -> bool:
    if not target_cities:
        return True
    if not city:
        return keep_unknown
    normalised_targets = {normalize_city(name, aliases) for name in target_cities}
    folded_targets = {norm_key_part(name) for name in normalised_targets if name}
    if city in normalised_targets or norm_key_part(city) in folded_targets:
        return True
    return keep_unknown
