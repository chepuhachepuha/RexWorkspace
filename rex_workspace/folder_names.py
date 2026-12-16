"""Transliterate supply folder names and learn unambiguous word corrections."""

import re
from datetime import date
from difflib import SequenceMatcher


WORD = re.compile(r"[^\W_]+")
DATE = re.compile(r"(?<![\d.])(\d{2})\.(\d{2})(?![\d.])")
CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
LETTERS = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    "a b v g d e yo j z i y k l m n o p r s t u f kh ts ch sh shch _ y _ e yu ya".split(),
    strict=True,
))
DEFAULT_WORDS = {"альфарекс": "alpharex"}


def source_parts(name: str, *, pdf: bool) -> tuple[str, str]:
    if pdf and name.lower().endswith(".pdf"):
        name = name[:-4]
    for match in DATE.finditer(name):
        day, month = map(int, match.groups())
        try:
            date(2000, month, day)
        except ValueError:
            continue
        return match[0], name[:match.start()] + " " + name[match.end():]
    return "", name


def transliterate_word(word: str, corrections: dict[str, str]) -> str:
    word = word.casefold()
    if word in corrections:
        return corrections[word]
    if word in DEFAULT_WORDS:
        return DEFAULT_WORDS[word]
    return "".join(LETTERS.get(char, char) for char in word).replace("_", "")


def suggested_name(name: str, *, pdf: bool, corrections: dict[str, str]) -> str:
    prefix, body = source_parts(name, pdf=pdf)
    body = WORD.sub(lambda match: transliterate_word(match[0], corrections), body)
    body = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", body)
    result = " ".join(f"{prefix} {body}".split()).strip(" .")
    return result.encode()[:150].decode(errors="ignore").rstrip(" .") or "postavka"


def learn_words(original: str, edited: str, *, pdf: bool, corrections: dict[str, str]) -> dict[str, str]:
    _, body = source_parts(original, pdf=pdf)
    _, edited_body = source_parts(edited, pdf=False)
    words = WORD.findall(body)
    expected = [transliterate_word(word, corrections) for word in words]
    actual = WORD.findall(edited_body.casefold())
    if len(expected) != len(actual):
        return {}
    changes = SequenceMatcher(None, expected, actual, autojunk=False).get_opcodes()
    if any((b - a) != (d - c) for _, a, b, c, d in changes):
        return {}
    variants: dict[str, set[str]] = {}
    for word, value in zip(words, actual, strict=True):
        if CYRILLIC.search(word) and re.fullmatch(r"[a-z0-9]+", value):
            variants.setdefault(word.casefold(), set()).add(value)
    return {
        word: value
        for word, values in variants.items() if len(values) == 1
        for value in values if value != transliterate_word(word, corrections)
    }
