"""Never plant a sensitive signal (Fauxx SensitiveAttributes and SensitivePurchases).

- Sensitive attributes (race, religion, sexual orientation, gender identity, disability, political affiliation) are
  never targeted: the adversarial allocator skips any category whose name matches.
- Purchase-intent segments are sold and a decoy visit attaches its segment to the real user's device, so no shop page
  about health, pharmacies, pregnancy and baby products, loans and debt, attorneys, alcohol, tobacco, gambling,
  firearms, adult products, dating, LGBTQ+, religion, funerals or DNA tests is ever visited: browsing on and search
  clicks skip a shop page whose address or link text names one of the listed words, in any of the four languages.
  Searches in the no-shop-click categories, and searches whose words name a sensitive purchase, never click a result
  on a shop's site at all.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

from . import assets

DENYLIST = ["race", "ethnicity", "religion", "religious", "sexual orientation", "sexuality", "gender identity",
            "transgender", "disability", "disabled", "political affiliation", "political party"]
_ATTRIBUTE_RES = [re.compile(r"\b" + re.escape(t) + r"\b", re.IGNORECASE) for t in DENYLIST]
_NON_WORD = re.compile(r"[\W_]+")
_COMBINING = re.compile(r"[̀-ͯ]+")


def matches_attribute(text: str) -> bool:
    text = text.replace("_", " ")
    return any(p.search(text) for p in _ATTRIBUTE_RES)


def plain(text: str) -> str:
    """Lower case without accents (й splits into и and a breve, so both sides go through it)."""
    return _COMBINING.sub("", unicodedata.normalize("NFD", text.lower()))


class SensitivePurchases:
    def __init__(self):
        data = assets.load("sensitive_purchases.json")
        self.shops = set(data["shops"])
        self.words = {plain(w) for w in data["words"]}
        self.stems = [plain(s) for s in data["stems"]]
        self.no_shop_click = set(data["no_shop_click_categories"])

    def is_shop(self, host: str) -> bool:
        h = host.lower().removeprefix("www.")
        return h in self.shops or any(h.endswith("." + s) for s in self.shops)

    def mentions_text(self, text: str) -> bool:
        words = [w for w in _NON_WORD.split(plain(text)) if w]
        if any(w in self.words or any(w.startswith(s) for s in self.stems) for w in words):
            return True
        return any(f"{a}-{b}" in self.words for a, b in zip(words, words[1:]))

    def mentions(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        return self.mentions_text(unquote(" ".join(x for x in (parts.path, parts.query) if x)))
