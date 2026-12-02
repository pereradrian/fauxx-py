"""Layer 3 synthetic personas and the per-persona habits (Fauxx PersonaGenerator, SearchHabits, SessionHabits).

A persona is a fake age range, profession, region and three interests. It lives 30-90 days (drawn each cycle), and
its habits are derived from its id through the portable hash, so they stay fixed for its life.
"""
from __future__ import annotations

import random
import time
import uuid
from dataclasses import asdict, dataclass, field

from . import assets
from .hashing import fraction, in_range, pick

MIN_ROTATION_DAYS, MAX_ROTATION_DAYS = 30, 90
MIN_DEMOGRAPHIC_MATCHES = 2
MAX_ATTEMPTS = 10
DAY = 86400

ENGINES = ["google", "bing", "duckduckgo", "yahoo", "yandex"]
ENGINE_SHARES = {
    "en": {"google": 867, "bing": 87, "yahoo": 26, "duckduckgo": 15, "yandex": 3},
    "es": {"google": 924, "bing": 40, "yahoo": 27, "duckduckgo": 5, "yandex": 1},
    "fr": {"google": 884, "bing": 57, "yahoo": 23, "duckduckgo": 7, "yandex": 1},
    "ru": {"yandex": 710, "google": 265, "bing": 10, "duckduckgo": 3, "yahoo": 1},
}


def engine_weight(engine: str, tag: str) -> int:
    return max(1, ENGINE_SHARES.get(tag, ENGINE_SHARES["en"]).get(engine, 1))


@dataclass
class Persona:
    id: str
    archetype: str
    age_range: str
    profession: str
    region: str
    interests: list[str]
    created_at: float
    expires_at: float

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Persona":
        return Persona(**{k: d[k] for k in Persona.__dataclass_fields__})


def _weighted(rng: random.Random, items: list, weights: list[float]):
    return rng.choices(items, weights=weights, k=1)[0]


def _matches(user: dict | None, age: str, profession: str, region: str) -> int:
    if not user:
        return 0
    return sum(1 for k, v in (("age_range", age), ("profession", profession), ("region", region)) if user.get(k) == v)


def generate(tag: str, rng: random.Random, weights: dict[str, float], user: dict | None, now: float | None = None,
             recent: list[str] | None = None) -> Persona:
    """A new persona far from the user (fewer than 2 matching demographics) and unlike the recent ones.

    English draws age, profession and region from the US census joint distribution and the interests from the
    distance rules' "close" lists; es/fr/ru draw from their hand-written templates. Interests are picked in
    proportion to the current targeting weights, so a persona leans away from the user's real interests too.
    """
    now = now or time.time()
    recent = recent or []
    rules = assets.load("demographic_distance_rules.json")
    best = None
    for _ in range(MAX_ATTEMPTS):
        if tag == "en":
            cells = assets.load("persona_distribution.json")["cells"]
            cell = _weighted(rng, cells, [c["weight"] for c in cells])
            age, prof, region, archetype = cell["age"], cell["profession"], cell["region"], "census"
            pool = []
            for r in rules:
                if r.get("ageRange") in (None, age) and r.get("profession") in (None, prof) and r.get("region") in (None, region):
                    pool += r.get("close", [])
            pool = sorted(set(pool)) or sorted(weights)
        else:
            templates = assets.localized("persona_templates", tag)
            t = rng.choice(templates)
            age, prof, region, archetype = t["ageRange"], t["profession"], t["region"], t["archetype"]
            pool = list(t["interests"])
        interests: list[str] = []
        candidates = [c for c in pool if c in weights] or sorted(weights)
        while candidates and len(interests) < 3:
            c = _weighted(rng, candidates, [weights.get(x, 1.0) for x in candidates])
            interests.append(c)
            candidates.remove(c)
        best = Persona(uuid.UUID(int=rng.getrandbits(128)).hex, archetype, age, prof, region, interests, now,
                       now + rng.uniform(MIN_ROTATION_DAYS, MAX_ROTATION_DAYS) * DAY)
        if _matches(user, age, prof, region) < MIN_DEMOGRAPHIC_MATCHES and archetype + age + prof not in recent:
            break
    return best


@dataclass
class SearchHabits:
    primary_engine: str
    primary_share: float
    refine_chance: float
    click_chance: float

    @staticmethod
    def derive(key: str, tag: str, allowed: list[str]) -> "SearchHabits":
        engines = allowed or ENGINES
        weights = [engine_weight(e, tag) for e in engines]
        point = pick(key, f"search:primary:{tag}", 0, sum(weights))
        primary = engines[-1]
        for e, w in zip(engines, weights):
            if point < w:
                primary = e
                break
            point -= w
        return SearchHabits(primary, fraction(key, "search:primary-share", 850, 950),
                            fraction(key, "search:refine", 150, 450), fraction(key, "search:click", 650, 900))

    def pick_engine(self, selectable: list[str], tag: str, rng: random.Random) -> str:
        if self.primary_engine in selectable and (len(selectable) == 1 or rng.random() < self.primary_share):
            return self.primary_engine
        others = [e for e in selectable if e != self.primary_engine] or selectable
        return _weighted(rng, others, [engine_weight(e, tag) for e in others])


@dataclass
class SessionHabits:
    key: str
    session_pace: float
    burst_mean: float
    think_median_s: float
    stay_on_topic: float
    break_median_s: float
    end_early: float
    browse_chance: float
    browse_mean: float
    wake_delay_s: float
    ramp_s: float
    wind_down_s: float
    late_night_chance: float
    weekend_ratio: float
    daily_spread: float = field(default=0.25)

    @staticmethod
    def derive(key: str) -> "SessionHabits":
        f = lambda d, lo, hi: fraction(key, f"session:{d}", lo, hi)  # noqa: E731
        i = lambda d, lo, hi: in_range(key, f"session:{d}", lo, hi)  # noqa: E731
        return SessionHabits(
            key=key, session_pace=f("pace", 1800, 2600), burst_mean=f("burst", 2500, 4000),
            think_median_s=i("think", 1000, 3000) / 1000, stay_on_topic=f("stay", 350, 650),
            break_median_s=i("break", 30, 60) * 60, end_early=f("end-early", 100, 300),
            browse_chance=f("browse", 450, 800), browse_mean=f("browse-mean", 1500, 3000),
            wake_delay_s=i("wake", 0, 120) * 60, ramp_s=i("ramp", 60, 180) * 60, wind_down_s=i("wind-down", 60, 180) * 60,
            late_night_chance=f("late-night", 50, 200), weekend_ratio=f("weekend", 600, 1800),
            daily_spread=f("daily-spread", 150, 350))
