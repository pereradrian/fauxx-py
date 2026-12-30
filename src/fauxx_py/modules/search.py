"""Search sessions (Fauxx SearchPoisonModule): one tab, a goal query, sometimes a few refinements, and often a click
on one or two results from the curated crawl-list sites, with a few seconds of dwell on each page.

- Goal: the grammar generator 60% of the time, otherwise a raw query-bank pick.
- Engine: the persona's usual engine 85-95% of the time, the rest weighted by real market share in the noise language.
- Session size by intensity: Low 2 refinements/1 click, Medium 3/2, High 1/1, Max a single query; 60 s budget.
- A bot check (Google /sorry, Yandex captcha, Bing turing captcha, HTTP 429/403) stops the session and holds the
  engine back (health.py); it is never solved or bypassed.
"""
from __future__ import annotations

import asyncio
import random
import time
from urllib.parse import quote_plus, urlsplit

from .. import custompool
from ..health import engine_key

ENGINE_HOST_FAMILIES = {"google", "gstatic", "googleadservices", "googlesyndication", "doubleclick", "youtube", "bing",
                        "microsoft", "msn", "live", "duckduckgo", "yahoo", "yimg", "yandex"}
POSITION_ADVANCE_P = 0.45
SESSION_BUDGET_S = 60.0
QUERY_DWELL_S = (2.0, 8.0)
LINK_DWELL_S = (3.0, 12.0)
GRAMMAR_SHARE = 0.60


def search_url(engine: str, query: str, loc) -> str:
    q = quote_plus(query)
    return {
        "google": f"https://www.google.com/search?q={q}&hl={loc.tag}&gl={loc.region}",
        "bing": f"https://www.bing.com/search?q={q}&setmkt={loc.tag}-{loc.region}",
        "duckduckgo": f"https://duckduckgo.com/?q={q}&kl={loc.tag}-{loc.region.lower()}",
        "yahoo": f"https://{loc.yahoo_prefix}search.yahoo.com/search?p={q}",
        "yandex": f"https://yandex.com/search/?text={q}&lang={loc.tag}",
    }[engine]


def is_challenge_url(url: str) -> bool:
    parts = urlsplit(url or "")
    host, path = (parts.hostname or "").lower(), parts.path
    labels = host.split(".")
    if labels and labels[0] == "www":
        labels = labels[1:]
    if labels and labels[0] == "google" and len(labels) in (2, 3):
        return path.startswith("/sorry")
    if "yandex" in labels:
        return path.startswith("/showcaptcha") or path.startswith("/checkcaptcha")
    if host == "bing.com" or host.endswith(".bing.com"):
        return path.startswith("/turing/captcha")
    return False


def session_bounds(actions_per_hour: int) -> tuple[int, int]:
    if actions_per_hour <= 12:
        return 2, 1
    if actions_per_hour <= 60:
        return 3, 2
    if actions_per_hour <= 200:
        return 1, 1
    return 0, 0


def select_links(hrefs: list[str], rng: random.Random, max_links: int, is_allowed, is_blocked) -> list[str]:
    """Up to max_links results: http(s), no engine/ad host families, one per host, curated hosts only, top-biased."""
    if max_links <= 0:
        return []
    pool, seen = [], set()
    for href in hrefs:
        if not href.startswith(("http://", "https://")):
            continue
        host = (urlsplit(href).hostname or "").lower()
        if not host or any(label in ENGINE_HOST_FAMILIES for label in host.split(".")) or host in seen:
            continue
        seen.add(host)
        if is_allowed(host) and not is_blocked(href):
            pool.append(href)
    picked = []
    while len(picked) < max_links and pool:
        i = 0
        while i < len(pool) - 1 and rng.random() < POSITION_ADVANCE_P:
            i += 1
        picked.append(pool.pop(i))
    return picked


class SearchModule:
    name = "search"
    action_type = "SEARCH_QUERY"

    def __init__(self, ctx):
        self.ctx = ctx

    def allowed_engines(self) -> list[str]:
        from ..store import ENGINES
        on = [e for e in ENGINES if self.ctx.store.get("engines").get(e)]
        return on or list(ENGINES)  # every engine switched off cannot be honoured: keep the module running

    def selectable(self) -> list[str]:
        return [e for e in self.allowed_engines() if not self.ctx.health.held(engine_key(e))]

    def held_back(self) -> bool:
        return not self.selectable()

    async def run(self, category: str, rng: random.Random) -> dict:
        c = self.ctx
        tag = c.locale.tag
        mine = c.store.get("custom_pool")["searches"]
        is_custom = custompool.draw_custom(len(mine), rng)
        if is_custom:
            goal = rng.choice(mine)
        else:
            goal = c.grammar.generate(category, tag, rng) if rng.random() < GRAMMAR_SHARE else c.bank.random_query(category, tag, rng)
        if not goal or (c.query_blocklist.is_blocked_any_locale(goal) if is_custom else c.query_blocklist.is_blocked(goal, tag)):
            return {"detail": "[BLOCKED] query suppressed by safety guard", "success": False}
        selectable = self.selectable()
        if not selectable:
            return {"detail": f"[{category}] search skipped: every enabled engine is backing off after a bot check",
                    "success": False}
        habits = c.search_habits(self.allowed_engines())
        engine = habits.pick_engine(selectable, tag, rng)
        detail = f"[{'CUSTOM' if is_custom else category}] {goal} · via {engine}"
        max_ref, max_links = session_bounds(c.rate())
        refinements = []
        if max_ref and not is_custom and rng.random() < habits.refine_chance:
            from ..queries import refine
            refinements = refine(goal, tag, rng.randint(1, max_ref), rng)
        deadline = time.monotonic() + SESSION_BUDGET_S
        page = await c.browser.page()
        load = await c.browser.goto(page, search_url(engine, goal, c.locale))
        c.crawl.learn(urlsplit(load.url).hostname or "", load.hosts)
        if self._bot_check(load):
            c.health.failure(engine_key(engine), "search_bot_wall")
            return {"detail": detail, "success": False, "meta": {"engine": engine, "failure": "bot check"}}
        if not load.ok:
            return {"detail": detail, "success": False, "meta": {"engine": engine, "failure": load.failure, "why": load.detail}}
        c.health.success(engine_key(engine))
        await asyncio.sleep(rng.uniform(*QUERY_DWELL_S))
        queries, links_followed = 1, 0
        for text in refinements:
            if time.monotonic() > deadline:
                break
            if not text or c.query_blocklist.is_blocked(text, tag):
                continue
            r = await c.browser.goto(page, search_url(engine, text, c.locale))
            if self._bot_check(r):
                c.health.failure(engine_key(engine), "search_bot_wall")
                return {"detail": detail, "success": True, "meta": {"engine": engine, "queries": queries, "stopped": "bot check"}}
            if r.ok:
                queries += 1
                await asyncio.sleep(rng.uniform(*QUERY_DWELL_S))
        if max_links and time.monotonic() < deadline and rng.random() < habits.click_chance:
            hrefs = [link["h"] for link in await c.browser.links(page)]
            # a search with no purchase to make never clicks a shop's result: a product page's address seldom names
            # its department, so "best blood pressure monitor" could otherwise end on one
            sp = c.crawl.sensitive
            no_shops = (category in sp.no_shop_click or sp.mentions_text(goal)
                        or any(sp.mentions_text(r) for r in refinements))

            def blocked(url: str) -> bool:
                host = urlsplit(url).hostname or ""
                return (c.domain_blocklist.is_url_blocked(url) or c.crawl.is_sensitive_shop_page(url)
                        or (no_shops and c.crawl.is_shop_host(host)))
            chosen = select_links(hrefs, rng, rng.randint(1, max_links), c.crawl.is_curated_host, blocked)
            for href in chosen:
                if time.monotonic() > deadline:
                    break
                r = await c.browser.click(page, href)
                if r.ok:
                    links_followed += 1
                    c.crawl.learn(urlsplit(r.url).hostname or "", r.hosts)
                    dwell = rng.uniform(*LINK_DWELL_S)
                    await asyncio.sleep(dwell)
                    links_followed += await c.browse_on(page, rng, deadline)
                    break  # the click left the results page; Fauxx reads on from there
        meta = {"engine": engine, "queries": queries}
        if is_custom:
            meta["custom"] = True
        if links_followed:
            meta["links"] = links_followed
        return {"detail": detail, "success": True, "meta": meta}

    @staticmethod
    def _bot_check(load) -> bool:
        return is_challenge_url(load.url) or load.status == 429 or (load.status == 403)
