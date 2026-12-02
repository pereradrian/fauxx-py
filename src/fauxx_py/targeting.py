"""The Demographic Distancing Engine (Fauxx TargetingEngine): four layers of weights per category, multiplied,
clamped at 0.001 (absence is a signal too) and normalized to sum to 1; an optional adversarial stage follows.

- Layer 0 (always): real-web popularity of each category, share ** 0.5 over its mean, at least 0.1.
- Layer 1 (optional self-report): categories close to the user's demographics or interests 0.15, distant ones 2.5;
  a custom interest that maps to a category counts as close, one that maps to none lightly damps everything (0.92).
- Layer 2 (optional ad-profile import): categories the platforms already gave the user 0.05 (0.02 when two imports in
  a row still hold it: "won't budge"), the others 3.0.
- Layer 3 (persona, on by default): the persona's interests 2.0, the rest 0.3.
- Adversarial allocation (off by default): see adversarial.py.
"""
from __future__ import annotations

import random

from . import adversarial, assets
from .mapper import map_interest
from .queries import CATEGORIES

L1_CLOSE, L1_DISTANT, L1_UNMAPPED_DAMP = 0.15, 2.5, 0.92
L2_CONFIRMED, L2_STICKY, L2_ABSENT = 0.05, 0.02, 3.0
L3_ALIGNED, L3_MISALIGNED = 2.0, 0.3
POPULARITY_EXPONENT, POPULARITY_MIN = 0.5, 0.1
TRUE_INTEREST_THRESHOLD = 0.5


def layer0() -> dict[str, float]:
    shares = assets.load("category_popularity.json")["shares"]
    raised = {c: float(shares[c]) ** POPULARITY_EXPONENT for c in CATEGORIES if c in shares}
    mean = sum(raised.values()) / len(raised) if raised else 1.0
    return {c: max(POPULARITY_MIN, raised[c] / mean) if c in raised else 1.0 for c in CATEGORIES}


def layer1(profile: dict | None) -> dict[str, float]:
    """profile: {age_range, profession, region, gender, interests: [CATEGORY...], custom_interests: [text...]}."""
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
    close = {c for c in profile.get("interests") or [] if c in weights}
    unmapped = False
    for text in profile.get("custom_interests") or []:
        m = map_interest(text)
        if m.category:
            close.add(m.category)
        elif m.confidence == "NONE" and text.strip():
            unmapped = True
    for c in close:
        weights[c] = min(weights[c], L1_CLOSE)
    if unmapped:  # we do not know what it is: damp everything a little rather than risk boosting a real interest
        weights = {c: w * L1_UNMAPPED_DAMP for c, w in weights.items()}
    return weights


def layer2(imported: dict[str, list[str]] | None, sticky: set[str] | None = None) -> dict[str, float]:
    confirmed = {c for cats in (imported or {}).values() for c in cats}
    if not confirmed:
        return {c: 1.0 for c in CATEGORIES}
    sticky = sticky or set()
    return {c: (L2_STICKY if c in sticky else L2_CONFIRMED) if c in confirmed else L2_ABSENT for c in CATEGORIES}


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
        raw[c] = w
    return adversarial.normalize(raw)


def baseline() -> dict[str, float]:
    """Layer 0 alone: the share each category would get if nothing else shaped the mix."""
    return adversarial.normalize(layer0())


def weights(profile: dict | None, imported: dict[str, list[str]] | None, persona_interests: list[str] | None,
            layers_on: dict[str, bool], sticky: set[str] | None = None, adversarial_on: bool = False) -> dict[str, float]:
    l0 = layer0()
    on1, on2, on3 = (layers_on.get(k, True) for k in ("self_report", "ad_import", "personas"))
    l1 = layer1(profile) if on1 else {}
    l2 = layer2(imported, sticky) if on2 else {}
    l3 = layer3(persona_interests) if on3 else {}
    combined = combine(l0, l1, l2, l3)
    if not adversarial_on:
        return combined
    # the "true interests" to hide come from what Layers 1 and 2 already say; nothing new is inferred
    protected = {c for c in CATEGORIES if (on1 and l1.get(c, 1.0) < TRUE_INTEREST_THRESHOLD)
                 or (on2 and l2.get(c, 1.0) < TRUE_INTEREST_THRESHOLD)}
    return adversarial.allocate(combined, protected)


def pick_category(w: dict[str, float], rng: random.Random) -> str:
    cats = list(w)
    return rng.choices(cats, weights=[w[c] for c in cats], k=1)[0]
