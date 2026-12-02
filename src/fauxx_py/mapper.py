"""Free text to a Fauxx category (Fauxx CategoryMapper and CustomInterestMapper): the bundled platform map, then whole
words of the category name, then keyword heuristics. Used for custom interests and ad-profile imports."""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import assets
from .queries import CATEGORIES

NON_LETTERS = re.compile(r"[^a-z]+")

HEURISTICS: list[tuple[tuple[str, ...], str]] = [
    (("game", "gaming"), "GAMING"), (("health", "medical", "doctor"), "MEDICAL"),
    (("sport", "fitness", "exercise"), "SPORTS"), (("travel", "vacation", "hotel"), "TRAVEL"),
    (("food", "recipe", "restaurant"), "FOOD"), (("tech", "software", "computer"), "TECHNOLOGY"),
    (("fashion", "clothing", "apparel"), "FASHION"), (("finance", "invest", "stock"), "FINANCE"),
    (("parent", "baby", "child"), "PARENTING"), (("auto", "car", "vehicle"), "AUTOMOTIVE"),
    (("home", "garden", "house"), "HOME_IMPROVEMENT"), (("music", "concert", "album"), "MUSIC"),
    (("beauty", "cosmetic", "makeup"), "BEAUTY"), (("cook", "baking", "kitchen"), "COOKING"),
    (("real estate", "property", "mortgage"), "REAL_ESTATE"), (("retire", "pension", "senior"), "RETIREMENT"),
    (("legal", "lawyer", "attorney"), "LEGAL"), (("farm", "agriculture", "crop"), "AGRICULTURE"),
    (("educat", "academic", "college"), "ACADEMIC"), (("pet", "dog", "cat"), "PETS"),
    (("entertain", "movie", "film"), "ENTERTAINMENT"), (("science", "research", "lab"), "SCIENCE"),
    (("business", "entrepreneur", "startup"), "BUSINESS"),
    (("hiking", "camping", "fishing", "outdoor", "hunting"), "OUTDOOR_RECREATION"),
    (("craft", "knitting", "pottery", "quilt", "scrapbook"), "CRAFTS"),
    (("history", "museum", "genealogy", "antique", "historical"), "HISTORY"),
    (("climate", "sustainability", "conservation", "renewable", "environment"), "ENVIRONMENT"),
    (("military", "veteran", "defense", "army", "navy"), "MILITARY_DEFENSE"),
    (("meditation", "astrology", "crystal", "holistic", "essential oil"), "WELLNESS_ALTERNATIVE"),
    (("dating", "relationship", "wedding", "marriage", "breakup"), "RELATIONSHIPS_DATING"),
]


def _whole(phrase: str, plural: bool) -> re.Pattern:
    return re.compile(r"(?<![^\W\d_])" + re.escape(phrase) + ("s?" if plural else "") + r"(?![^\W\d_])")


def _has(lower: str, words: list[str], keyword: str) -> bool:
    if " " in keyword:
        return keyword in lower
    return any(w == keyword or w == keyword + "s" or (len(keyword) >= 4 and w.startswith(keyword)) for w in words)


def map_category(text: str) -> str | None:
    text = (text or "").strip()
    if not text:
        return None
    table = assets.load("platform_category_map.json")
    exact = table.get(text) or next((v for k, v in table.items() if k.lower() == text.lower()), None)
    if exact in CATEGORIES:
        return exact
    lower = text.lower()
    for category in CATEGORIES:
        words = category.lower().replace("_", " ")
        if _whole(words, True).search(lower) or (len(lower) >= 4 and _whole(lower, False).search(words)):
            return category
    parts = [w for w in NON_LETTERS.split(lower) if w]
    for keywords, category in HEURISTICS:
        if any(_has(lower, parts, k) for k in keywords):
            return category
    return None


@dataclass
class InterestMapping:
    interest: str
    category: str | None
    confidence: str  # HIGH | LOW | NONE


def map_interest(interest: str) -> InterestMapping:
    text = (interest or "").strip()
    category = map_category(text) if text else None
    if category is None:
        return InterestMapping(text, None, "NONE")
    words = category.lower().replace("_", " ")
    high = text.lower() in words or words in text.lower()
    return InterestMapping(text, category, "HIGH" if high else "LOW")
