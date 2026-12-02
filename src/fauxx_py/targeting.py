"""The Demographic Distancing Engine (Fauxx TargetingEngine): four layers of weights per category, multiplied,
clamped at 0.001 (absence is a signal too) and normalized to sum to 1.

- Layer 0 (always): real-web popularity, share ** 0.5 over its mean, at least 0.1.
- Layer 1 (optional self-report): categories close to the user's demographics or interests 0.15, distant ones 2.5.
- Layer 2 (optional ad-profile import): categories the platforms already gave the user 0.05, the others 3.0.
- Layer 3 (persona, on by default): the persona's interests 2.0, the rest 0.3.
"""
from __future__ import annotations

import random

from . import assets
from .queries import CATEGORIES

L1_CLOSE, L1_DISTANT = 0.15, 2.5
L2_CONFIRMED, L2_ABSENT = 0.05, 3.0
L3_ALIGNED, L3_MISALIGNED = 2.0, 0.3
POPULARITY_EXPONENT, POPULARITY_MIN = 0.5, 0.1
MIN_WEIGHT = 0.001


def layer0() -> dict[str, float]:
    shares = assets.load("category_popularity.json")["shares"]
    raised = {c: float(shares[c]) ** POPULARITY_EXPONENT for c in CATEGORIES if c in shares}
    mean = sum(raised.values()) / len(raised) if raised else 1.0
    return {c: max(POPULARITY_MIN, raised[c] / mean) if c in raised else 1.0 for c in CATEGORIES}


def layer1(profile: dict | None) -> dict[str, float]:
    """profile: {age_range, profession, region, gender, interests: [CATEGORY...]}; None = skipped."""
    weights = {c: 1.0 for c in CATEGORIES}
    if not profile:
        return weights
    keys = {"ageRange": "age_range", "profession": "profession", "region": "region", "gender": "gender"}
    for rule in assets.load("demographic_distance_rules.json"):
        conditions = {k: v for k, v in rule.items() if k in keys}
        if not conditions or any(profile.get(keys[k]) != v for k, v in conditions.items()):
            continue
        for c in rule.get("distant", []):
            if c in weights and weights[c] >= 1.0:
                weights[c] = L1_DISTANT
        for c in rule.get("close", []):
            if c in weights:
                weights[c] = L1_CLOSE
    for c in profile.get("interests") or []:
        if c in weights:
            weights[c] = L1_CLOSE
    return weights


def layer2(imported: list[str] | None) -> dict[str, float]:
    if not imported:
        return {c: 1.0 for c in CATEGORIES}
    confirmed = set(imported)
    return {c: L2_CONFIRMED if c in confirmed else L2_ABSENT for c in CATEGORIES}


def layer3(interests: list[str] | None) -> dict[str, float]:
    if not interests:
        return {c: 1.0 for c in CATEGORIES}
    return {c: L3_ALIGNED if c in interests else L3_MISALIGNED for c in CATEGORIES}


def combine(*layers: dict[str, float]) -> dict[str, float]:
    raw = {}
    for c in CATEGORIES:
        w = 1.0
        for layer in layers:
            w *= layer.get(c, 1.0)
        raw[c] = max(MIN_WEIGHT, w)
    total = sum(raw.values())
    return {c: w / total for c, w in raw.items()}


def weights(profile: dict | None, imported: list[str] | None, persona_interests: list[str] | None,
            layers_on: dict[str, bool]) -> dict[str, float]:
    return combine(layer0(),
                   layer1(profile) if layers_on.get("self_report", True) else {},
                   layer2(imported) if layers_on.get("ad_import", True) else {},
                   layer3(persona_interests) if layers_on.get("personas", True) else {})


def pick_category(w: dict[str, float], rng: random.Random) -> str:
    cats = list(w)
    return rng.choices(cats, weights=[w[c] for c in cats], k=1)[0]
