"""Adversarial allocation and profile drift (Fauxx AdversarialAllocator, BrokerSurrogate, CooccurrenceTable,
ProfileDriftMetric, ProfileDriftCalculator).

The surrogate scores what an ad broker might INFER from a category distribution:
    score(c) = sigmoid(bias + selfCoef * own(c) + neighborCoef * neighbors(c))
with the masses scaled by the number of categories. It is a designed prior (hand-curated affinity clusters), not
measured broker statistics. The allocator then nudges the weights, by coordinate descent over multiplicative factors
and within a KL budget of the input, to drive that inference DOWN for the categories the user really leans toward,
directly and through their co-occurring neighbours. It never touches a sensitive category.
"""
from __future__ import annotations

import math

from . import assets
from .queries import CATEGORIES
from .sensitive import matches_attribute

MIN_WEIGHT = 0.001
DEFAULT_KL_BUDGET = 0.15
PASSES = 10
FACTORS = (0.4, 0.6, 0.8, 1.25, 1.7, 2.5)
EPS = 1e-6


def normalize(weights: dict[str, float]) -> dict[str, float]:
    """Fauxx WeightNormalizer.normalizeComplete: every category present, floored at MIN_WEIGHT, summing to ~1."""
    clamped = {c: max(weights.get(c, MIN_WEIGHT), MIN_WEIGHT) for c in CATEGORIES}
    total = sum(clamped.values())
    first = {c: max(v / total, MIN_WEIGHT) for c, v in clamped.items()}
    second = sum(first.values())
    return {c: max(v / second, MIN_WEIGHT) for c, v in first.items()}


class Cooccurrence:
    def __init__(self):
        self.neighbors: dict[str, dict[str, float]] = {}
        self.bias, self.self_coef, self.neighbor_coef = -2.0, 6.0, 3.0
        try:
            data = assets.load("ad_category_cooccurrence.json")
            for e in data.get("affinities", []):
                a, b, w = e.get("a"), e.get("b"), min(1.0, max(0.0, float(e.get("w", 0))))
                if a in CATEGORIES and b in CATEGORIES and a != b and w > 0:
                    self.neighbors.setdefault(a, {})[b] = w
                    self.neighbors.setdefault(b, {})[a] = w
            m = data.get("model") or {}
            if m.get("selfCoef") or m.get("neighborCoef"):
                self.bias, self.self_coef, self.neighbor_coef = m["bias"], m["selfCoef"], m["neighborCoef"]
        except (OSError, ValueError, KeyError, TypeError):
            self.neighbors = {}


def infer(weights: dict[str, float], table: Cooccurrence) -> dict[str, float]:
    n = len(CATEGORIES)
    out = {}
    for c in CATEGORIES:
        own = weights.get(c, 0.0) * n
        neigh = sum(a * weights.get(nb, 0.0) * n for nb, a in table.neighbors.get(c, {}).items())
        out[c] = 1.0 / (1.0 + math.exp(-(table.bias + table.self_coef * own + table.neighbor_coef * neigh)))
    return out


def kl_weights(p: dict[str, float], q: dict[str, float]) -> float:
    eps = 1e-9
    pt = sum(p.get(c, 0.0) + eps for c in CATEGORIES)
    qt = sum(q.get(c, 0.0) + eps for c in CATEGORIES)
    s = 0.0
    for c in CATEGORIES:
        pi, qi = (p.get(c, 0.0) + eps) / pt, (q.get(c, 0.0) + eps) / qt
        s += pi * math.log(pi / qi)
    return s


def allocate(combined: dict[str, float], protected: set[str], kl_budget: float = DEFAULT_KL_BUDGET,
             table: Cooccurrence | None = None) -> dict[str, float]:
    table = table or Cooccurrence()
    allowed = [c for c in CATEGORIES if not matches_attribute(c)]
    protected = {c for c in protected if c in allowed}
    if not protected:
        return combined
    current = normalize(combined)

    def objective(w):
        inferred = infer(w, table)
        return sum(inferred.get(c, 0.0) for c in protected)

    current_obj = objective(current)
    for _ in range(PASSES):
        for cat in allowed:
            best, best_obj = current, current_obj
            for factor in FACTORS:
                raw = dict(current)
                raw[cat] = raw.get(cat, MIN_WEIGHT) * factor
                cand = normalize(raw)
                if kl_weights(cand, combined) > kl_budget:
                    continue
                obj = objective(cand)
                if obj < best_obj - EPS:
                    best, best_obj = cand, obj
            current, current_obj = best, best_obj
    return current


# ---- profile drift over imported snapshots ---------------------------------------------------------------------
def kl_sets(current: set[str], baseline: set[str]) -> float:
    """KL(current || baseline) over the categories, Laplace-smoothed with 0.5 so it stays finite."""
    n = len(CATEGORIES)

    def dist(s):
        denom = len(s) + 0.5 * n
        return {c: ((1.0 if c in s else 0.0) + 0.5) / denom for c in CATEGORIES}

    p, q = dist(current), dist(baseline)
    return sum(p[c] * math.log(p[c] / q[c]) for c in CATEGORIES if p[c] > 0)


def _latest(snaps: list[dict], series: str | None = None) -> set[str]:
    """Union of each platform's latest snapshot, optionally within one series."""
    by_platform: dict[str, dict] = {}
    for s in snaps:
        if series and s["series"] != series:
            continue
        if s["platform"] not in by_platform or s["at"] > by_platform[s["platform"]]["at"]:
            by_platform[s["platform"]] = s
    return {c for s in by_platform.values() for c in s["categories"]}


def drift(snaps: list[dict]) -> dict:
    """{state: NOT_IMPORTED|COLLECTING|AVAILABLE|NO_PROFILE, kl}. Needs two imports of one platform.

    It can reflect the platform retraining its own model, not only Fauxx's effect: an indicator, not proof."""
    if not snaps:
        return {"state": "NOT_IMPORTED", "kl": None}
    if not _latest(snaps):
        return {"state": "NO_PROFILE", "kl": None}
    base, cur = set(), set()
    for platform in {s["platform"] for s in snaps}:
        mine = sorted((s for s in snaps if s["platform"] == platform and s["series"] == "POISONED"), key=lambda s: s["at"])
        if len(mine) >= 2:
            base |= set(mine[0]["categories"])
            cur |= set(mine[-1]["categories"])
    if not base and not cur:
        return {"state": "COLLECTING", "kl": None}
    return {"state": "AVAILABLE", "kl": kl_sets(cur, base)}


def control_divergence(snaps: list[dict]) -> dict:
    """KL of the latest POISONED profile from the latest CONTROL one: how far the decoys moved your account away from
    an account you never poison. COLLECTING until both exist."""
    poisoned, control = _latest(snaps, "POISONED"), _latest(snaps, "CONTROL")
    if not poisoned or not control:
        return {"state": "COLLECTING", "kl": None}
    return {"state": "AVAILABLE", "kl": kl_sets(poisoned, control)}


def sticky_confirmed(snaps: list[dict]) -> set[str]:
    """Categories present in BOTH of a platform's two most recent POISONED snapshots: confirmed and not budging."""
    out: set[str] = set()
    for platform in {s["platform"] for s in snaps}:
        mine = sorted((s for s in snaps if s["platform"] == platform and s["series"] == "POISONED"),
                      key=lambda s: s["at"], reverse=True)[:2]
        if len(mine) == 2:
            out |= set(mine[0]["categories"]) & set(mine[1]["categories"])
    return out
