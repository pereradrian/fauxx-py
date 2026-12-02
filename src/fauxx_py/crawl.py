"""The category-weighted crawl list (Fauxx CrawlListManager, SitePopularity, SiteHabits, PageDependencies).

- ~2,600 English pages (smaller es/fr/ru lists), each tagged with a category; part are advertisers' landing pages.
- Within a category, sites are drawn by Tranco popularity, rank ** -0.7 (ranks under 100 count as 100, unranked as
  2,000,000), with no site above 30% of a draw.
- Each persona has 5-15 favourite sites from its interests, visited 30-60% of the time when one fits the category
  (Zipf 1, 1/2, 1/3...), and its own share of landing-page visits (12.5-28.5%).
- At most one visit per domain every 5 seconds; held-back URLs and domains are skipped.
"""
from __future__ import annotations

import random
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import assets, custompool
from .hashing import fraction, in_range, pick
from .sensitive import SensitivePurchases

ALPHA, RANK_CAP, UNRANKED, MAX_SITE_SHARE = 0.7, 100, 2_000_000, 0.3
MIN_DOMAIN_INTERVAL = 5.0
TYPICAL_HOSTS = ["fonts.googleapis.com", "fonts.gstatic.com", "www.gstatic.com", "ajax.googleapis.com",
                 "www.googletagmanager.com", "www.google-analytics.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net",
                 "static.cloudflareinsights.com", "connect.facebook.net", "securepubads.g.doubleclick.net",
                 "pagead2.googlesyndication.com", "tpc.googlesyndication.com", "cdn.cookielaw.org",
                 "consent.cookiebot.com", "use.typekit.net", "static.hotjar.com", "i.ytimg.com"]
MAX_DEP_SITES, MAX_DEP_HOSTS = 300, 25


@dataclass(frozen=True)
class Entry:
    url: str
    category: str
    landing: bool
    custom: bool = False

    @property
    def domain(self) -> str:
        return (urlsplit(self.url).hostname or "").lower()


def site_of(host: str) -> str:
    ranks = assets.load("site_popularity.json")["ranks"]
    labels = host.lower().split(".")
    for i in range(len(labels) - 1):
        cand = ".".join(labels[i:])
        if cand in ranks:
            return cand
    return host[4:] if host.startswith("www.") else host


def weight_of(site: str) -> float:
    rank = assets.load("site_popularity.json")["ranks"].get(site, UNRANKED)
    return max(rank, RANK_CAP) ** -ALPHA


def capped_shares(weights: dict[str, float], cap: float = MAX_SITE_SHARE) -> dict[str, float]:
    """Shares proportional to weight with none above `cap` (or an even share when too few sites)."""
    if not weights:
        return {}
    cap = max(cap, 1.0 / len(weights))
    shares, fixed = {}, {}
    free = dict(weights)
    budget = 1.0
    while free:
        total = sum(free.values())
        over = {s: w for s, w in free.items() if w / total * budget > cap}
        if not over:
            shares.update({s: w / total * budget for s, w in free.items()})
            break
        for s in over:
            fixed[s] = cap
            free.pop(s)
        budget = 1.0 - sum(fixed.values())
    shares.update(fixed)
    return shares


class CrawlList:
    def __init__(self, tag: str, domain_blocklist, health, clock=time.time):
        raw = assets.localized("crawl_urls", tag) if tag != "en" else assets.load("crawl_urls.json")
        self.entries = [Entry(e["url"], e["category"], "intent" in e) for e in raw
                        if not domain_blocklist.is_url_blocked(e["url"])]
        self.by_cat: dict[str, list[Entry]] = {}
        for e in self.entries:
            self.by_cat.setdefault(e.category, []).append(e)
        self.curated_hosts = {e.domain for e in self.entries} | {site_of(e.domain) for e in self.entries}
        self.sensitive = SensitivePurchases()
        self.shop_hosts = {e.domain.removeprefix("www.") for e in self.entries if e.landing}
        self.blocklist, self.health, self.clock = domain_blocklist, health, clock
        self.last_visit: dict[str, float] = {}
        self.deps: OrderedDict[str, list[str]] = OrderedDict()

    def is_curated_host(self, host: str) -> bool:
        host = host.lower()
        return host in self.curated_hosts or site_of(host) in self.curated_hosts

    def is_shop_host(self, host: str) -> bool:
        h = host.lower().removeprefix("www.")
        return self.sensitive.is_shop(h) or any(h == s or h.endswith("." + s) for s in self.shop_hosts)

    def is_sensitive_shop_page(self, url: str, link_text: str = "") -> bool:
        """A shop page whose address or link text names a sensitive purchase: never visited."""
        host = urlsplit(url).hostname or ""
        return bool(host) and self.is_shop_host(host) and (self.sensitive.mentions(url) or self.sensitive.mentions_text(link_text))

    def favourites(self, persona_key: str, interests: list[str]) -> list[str]:
        sites = sorted({site_of(e.domain) for c in interests for e in self.by_cat.get(c, [])})
        count = min(len(sites), in_range(persona_key, "sites:count", 5, 15))
        out = []
        for i in range(count):
            rest = [s for s in sites if s not in out]
            out.append(rest[pick(persona_key, "sites", i, len(rest))])
        return out

    def _eligible(self, e: Entry, now: float) -> bool:
        from .health import domain_key, url_key
        return not (self.health.held(url_key(e.url)) or self.health.held(domain_key(e.domain)))

    def next(self, category: str | None, rng: random.Random, persona_key: str = "", interests: list[str] | None = None,
             custom_sites: list[str] | None = None) -> tuple[Entry, float] | None:
        """(entry, seconds to wait for its domain's rate limit), or None when nothing is eligible."""
        now = self.clock()
        if custompool.draw_custom(len(custom_sites or []), rng):
            mine = [Entry(u, category or "CUSTOM", False, True) for u in custom_sites
                    if custompool.is_dispatchable_url(u) and not self.blocklist.is_url_blocked(u)]
            mine = [e for e in mine if self._eligible(e, now)]
            if mine:
                e = rng.choice(mine)
                return e, max(0.0, self.last_visit.get(e.domain, 0) + MIN_DOMAIN_INTERVAL - now)
        pool = [e for e in (self.by_cat.get(category, []) if category else self.entries) if self._eligible(e, now)]
        if not pool:
            return None
        if persona_key:
            landing_share = fraction(persona_key, "sites:landing", 125, 285)
            landing = [e for e in pool if e.landing]
            editorial = [e for e in pool if not e.landing]
            if landing and editorial:
                pool = landing if rng.random() < landing_share else editorial
            favs = [s for s in self.favourites(persona_key, interests or []) if any(site_of(e.domain) == s for e in pool)]
            if favs and rng.random() < fraction(persona_key, "sites:share", 300, 600):
                site = rng.choices(favs, weights=[1 / (i + 1) for i in range(len(favs))], k=1)[0]
                pool = [e for e in pool if site_of(e.domain) == site]
        by_site: dict[str, list[Entry]] = {}
        for e in pool:
            by_site.setdefault(site_of(e.domain), []).append(e)
        shares = capped_shares({s: weight_of(s) for s in by_site})
        site = rng.choices(list(shares), weights=list(shares.values()), k=1)[0]
        entry = rng.choice(by_site[site])
        wait = max(0.0, self.last_visit.get(entry.domain, 0) + MIN_DOMAIN_INTERVAL - now)
        return entry, wait

    def mark_visited(self, domain: str) -> None:
        self.last_visit[domain.lower()] = self.clock()

    # DNS dependency sets, learned from our own visits; memory only --------------------------------------------
    def learn(self, page_host: str, hosts: list[str]) -> None:
        page_host = page_host.lower()
        seen = [h for h in dict.fromkeys(x.lower() for x in hosts) if h and h != page_host][:MAX_DEP_HOSTS]
        if seen:
            self.deps[page_host] = seen
            self.deps.move_to_end(page_host)
            while len(self.deps) > MAX_DEP_SITES:
                self.deps.popitem(last=False)

    def dependencies(self, host: str, rng: random.Random) -> list[str]:
        known = self.deps.get(host.lower())
        if known:
            return list(known)
        return rng.sample(TYPICAL_HOSTS, rng.randint(3, 8))
