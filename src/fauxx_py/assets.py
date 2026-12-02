"""Bundled data files (ported unchanged from Fauxx's app/src/main/assets) and the noise languages."""
from __future__ import annotations

import functools
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent / "assets"


@dataclass(frozen=True)
class Locale:
    """A noise language: which corpus, blocklist and search parameters a search uses (Fauxx SupportedLocale)."""
    tag: str
    region: str
    yahoo_prefix: str


LOCALES = {
    "en": Locale("en", "US", ""),
    "es": Locale("es", "ES", "es."),
    "fr": Locale("fr", "FR", "fr."),
    "ru": Locale("ru", "RU", ""),
}


def locale(tag: str | None) -> Locale:
    return LOCALES.get((tag or "en").lower()[:2], LOCALES["en"])


@functools.lru_cache(maxsize=None)
def load(name: str):
    """A JSON asset by relative path; FileNotFoundError when it is missing."""
    with open(ROOT / name, encoding="utf-8") as f:
        return json.load(f)


def localized(base: str, tag: str):
    """`<base>/<tag>.json` for a non-English locale, `<base>.json` for English."""
    return load(f"{base}.json") if tag == "en" else load(f"{base}/{tag}.json")


def exists(name: str) -> bool:
    return (ROOT / name).is_file()
