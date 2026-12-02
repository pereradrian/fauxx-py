"""Query generation ported from Fauxx: query banks, a Markov (bigram) generator, the per-install grammar style and
localized refinement templates. Every output passes the query blocklist before it is returned."""
from __future__ import annotations

import random
from collections import defaultdict

from . import assets
from .blocklist import QueryBlocklist

CATEGORIES = sorted(p.stem.upper() for p in (assets.ROOT / "query_banks").glob("*.json"))

REFINEMENTS = {
    "en": ["best %s", "%s reviews", "%s price", "%s near me", "how to choose %s", "%s for beginners", "is %s worth it",
           "%s alternatives", "%s comparison", "%s buying guide", "cheap %s", "%s deals", "top rated %s",
           "%s recommendations", "%s pros and cons", "%s tips"],
    "es": ["mejor %s", "%s opiniones", "%s precio", "%s cerca de mí", "cómo elegir %s", "%s para principiantes",
           "%s alternativas", "%s comparativa", "%s barato", "%s ofertas", "%s recomendaciones"],
    "fr": ["meilleur %s", "%s avis", "%s prix", "%s près de chez moi", "comment choisir %s", "%s pour débutants",
           "%s alternatives", "%s comparatif", "%s pas cher", "%s promotions", "%s recommandations"],
    "ru": ["лучший %s", "%s отзывы", "%s цена", "%s рядом со мной", "как выбрать %s", "%s для начинающих",
           "%s аналоги", "%s сравнение", "%s недорого", "%s скидки", "%s рекомендации"],
}
REFORMULATE_FRACTION = 0.30
MAX_RESAMPLE_ATTEMPTS = 5
END = "\x00"


def refine(goal: str, tag: str, count: int, rng: random.Random) -> list[str]:
    """`count` distinct in-topic refinements of `goal`; 30% of 3+-word goals lose an edge word first."""
    templates = REFINEMENTS.get(tag, REFINEMENTS["en"])[:]
    rng.shuffle(templates)
    out = []
    for template in templates[:max(0, min(count, len(templates)))]:
        words = goal.split()
        core = goal
        if len(words) >= 3 and rng.random() < REFORMULATE_FRACTION:
            core = " ".join(words[1:] if rng.random() < 0.5 else words[:-1])
        out.append(template.replace("%s", core))
    return out


class QueryBank:
    """The bundled queries per category and locale, pre-filtered by the blocklist at load time."""

    def __init__(self, blocklist: QueryBlocklist):
        self.blocklist = blocklist
        self._cache: dict[tuple[str, str], list[str]] = {}

    def queries(self, category: str, tag: str) -> list[str]:
        key = (category, tag)
        if key not in self._cache:
            name = category.lower()
            path = f"query_banks/{name}.json" if tag == "en" else f"query_banks/{tag}/{name}.json"
            raw = assets.load(path) if assets.exists(path) else assets.load(f"query_banks/{name}.json")
            self._cache[key] = [q for q in raw if isinstance(q, str) and not self.blocklist.is_blocked(q, tag)]
        return self._cache[key]

    def random_query(self, category: str, tag: str, rng: random.Random) -> str:
        pool = self.queries(category, tag)
        return rng.choice(pool) if pool else ""


class MarkovGenerator:
    """Bigram model over a category's corpus; resampled until the output is permitted, else a corpus pick."""

    def __init__(self, bank: QueryBank):
        self.bank = bank
        self._models: dict[tuple[str, str], tuple[list[str], dict[str, list[str]]]] = {}

    def _model(self, category: str, tag: str):
        key = (category, tag)
        if key not in self._models:
            starts, nexts = [], defaultdict(list)
            for q in self.bank.queries(category, tag):
                words = q.split()
                if not words:
                    continue
                starts.append(words[0])
                for a, b in zip(words, words[1:] + [END]):
                    nexts[a].append(b)
            self._models[key] = (starts, dict(nexts))
        return self._models[key]

    def generate(self, category: str, tag: str, rng: random.Random, target_length: int | None = None) -> str:
        starts, nexts = self._model(category, tag)
        if not starts:
            return ""
        target = target_length or rng.randint(3, 8)
        for _ in range(MAX_RESAMPLE_ATTEMPTS):
            words = [rng.choice(starts)]
            while len(words) < target:
                options = nexts.get(words[-1])
                if not options:
                    break
                nxt = rng.choice(options)
                if nxt == END:
                    break
                words.append(nxt)
            text = " ".join(words)
            if len(words) >= 3 and not self.bank.blocklist.is_blocked(text, tag):
                return text
        return self.bank.random_query(category, tag, rng)


class InstallStyle:
    """Per-install grammar style from a persisted seed, so two installs refine the same head differently."""

    def __init__(self, seed: int):
        r = random.Random(seed)
        self.markov_head_probability = 0.40 + r.random() * 0.50
        self.refine_probability = 0.20 + r.random() * 0.50


class GrammarGenerator:
    """Head from Markov or the corpus (per-install mix), optionally wrapped in a refinement template."""

    def __init__(self, bank: QueryBank, markov: MarkovGenerator, install_seed: int):
        self.bank, self.markov, self.style = bank, markov, InstallStyle(install_seed)

    def generate(self, category: str, tag: str, rng: random.Random) -> str:
        for _ in range(MAX_RESAMPLE_ATTEMPTS):
            if rng.random() < self.style.markov_head_probability:
                head = self.markov.generate(category, tag, rng)
            else:
                head = self.bank.random_query(category, tag, rng)
            if not head:
                continue
            text = refine(head, tag, 1, rng)[0] if rng.random() < self.style.refine_probability else head
            if not self.bank.blocklist.is_blocked(text, tag):
                return text
        return self.markov.generate(category, tag, rng)
