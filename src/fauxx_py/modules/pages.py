"""Page visits (Fauxx CookieSaturationModule and AdPollutionModule) and reading on within a site (SiteBrowsing).

- Cookie saturation: a category-weighted crawl-list page, 2-10 s dwell, so trackers set cookies across topics.
- Ad pollution: the same with 3-15 s dwell; 10% of the time an ad-preference dashboard instead. Never clicks an ad,
  adds to a cart or triggers a conversion: every load is a plain page view.
- Reading on: after a page loads, the persona often (45-80%) follows 1-3 of the page's own same-site links, never
  account, login, cart, checkout, sharing, admin, feed or file links, at least 5 s apart.
"""
from __future__ import annotations

import asyncio
import math
import random
import re
import time
from urllib.parse import unquote, urlsplit

from ..health import domain_key, url_key

AD_DASHBOARDS = ["https://adssettings.google.com/", "https://optout.aboutads.info/",
                 "https://www.networkadvertising.org/choices/"]
SKIPPED_WORDS = {
    "login", "logout", "log-in", "log-out", "signin", "sign-in", "signout", "sign-out", "signup", "sign-up", "register",
    "registration", "account", "my-account", "myaccount", "profile", "password", "auth", "oauth", "sso", "cart", "basket",
    "checkout", "subscribe", "unsubscribe", "subscription", "newsletter", "donate", "payment", "billing", "share", "print",
    "email", "admin", "wp-admin", "wp-login", "feed", "rss", "preferences", "settings", "privacy-settings",
    "cookie-settings", "bag", "shopping-bag", "shopping-cart", "wishlist", "favorites", "favourites", "orders",
    "order-status", "panier", "compte", "mon-compte", "connexion", "commande", "commandes", "liste-de-souhaits",
    "carrito", "cesta", "cuenta", "mi-cuenta", "pedido", "pedidos", "iniciar-sesion", "favoritos", "korzina", "lk",
    "zakaz", "zakazy", "izbrannoe", "vhod", "addtocart", "add-to-cart", "add_to_cart", "addtobasket", "add-to-basket",
    "addtobag", "add-to-bag", "addtowishlist", "add-to-wishlist", "buy-now", "buynow"}
SKIPPED_EXTENSIONS = {"pdf", "zip", "rar", "7z", "gz", "apk", "exe", "dmg", "msi", "jpg", "jpeg", "png", "gif", "webp",
                      "svg", "mp3", "mp4", "mov", "avi", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "xml",
                      "json", "ics"}
MIN_SAME_SITE_GAP = 5.0
MAX_DEPTH_WEIGHT = 3
MAX_BROWSE = 3


def normalize(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/")


def same_site_candidates(hrefs: list[str], page_url: str, visited: set[str], is_blocked, is_harmful) -> list[str]:
    base = (urlsplit(page_url).hostname or "").lower().removeprefix("www.")
    out = []
    for href in hrefs:
        parts = urlsplit(href)
        host = (parts.hostname or "").lower().removeprefix("www.")
        if parts.scheme not in ("http", "https") or host != base or normalize(href) in visited:
            continue
        path = unquote(parts.path + "?" + parts.query).lower()
        tokens = set(re.split(r"[/?&=.#]+", path)) | set(re.split(r"[/?&=.#_+-]+", path))
        if tokens & SKIPPED_WORDS or path.rsplit(".", 1)[-1].split("?")[0] in SKIPPED_EXTENSIONS:
            continue
        if is_blocked(href) or is_harmful(re.sub(r"[-_/+.=&?]+", " ", path).strip()):
            continue
        out.append(href)
    return list(dict.fromkeys(normalize(h) for h in out))


def pick_deeper(cands: list[str], rng: random.Random) -> str:
    weights = [min(MAX_DEPTH_WEIGHT, max(1, len([p for p in urlsplit(c).path.split("/") if p]))) for c in cands]
    return rng.choices(cands, weights=weights, k=1)[0]


class PageModule:
    action_type = "PAGE_VISIT"

    def __init__(self, ctx, name: str):
        self.ctx, self.name = ctx, name
        self.action_type = "COOKIE_HARVEST" if name == "cookie_saturation" else "PAGE_VISIT"
        self.dwell = (2.0, 10.0) if name == "cookie_saturation" else (3.0, 15.0)

    def held_back(self) -> bool:
        return False

    async def run(self, category: str, rng: random.Random) -> dict:
        c = self.ctx
        entry = None
        if self.name == "ad_pollution" and rng.random() < 0.10:
            url = rng.choice(AD_DASHBOARDS)
        else:
            sites = c.store.get("custom_pool")["sites"]
            nxt = (c.crawl.next(category, rng, c.persona_key("SITES"), c.persona_interests("SITES"), sites)
                   or c.crawl.next(None, rng))
            if nxt is None:
                return {"detail": "No eligible URL", "success": False}
            entry, wait = nxt
            if wait:
                await asyncio.sleep(wait)
            url = entry.url
        c.crawl.mark_visited(urlsplit(url).hostname or "")
        page = await c.browser.page()
        load = await c.browser.goto(page, url)
        c.crawl.learn(urlsplit(url).hostname or "", load.hosts)
        meta = {}
        if entry is not None:
            if load.ok:
                c.health.success(url_key(url))
                c.health.success(domain_key(entry.domain))
            elif load.failure in ("dead_url",):
                c.health.failure(url_key(url), "dead_url")
            elif load.failure in ("dead_host", "bot_wall", "transient"):
                c.health.failure(domain_key(entry.domain), load.failure)
            if entry.landing:
                meta["landing"] = True
            if entry.custom:
                meta["custom"] = True
        if not load.ok:
            meta["failure"] = load.failure
            meta["why"] = load.detail
            return {"detail": url, "success": False, "meta": meta}
        await asyncio.sleep(rng.uniform(*self.dwell))
        if entry is not None:
            followed = await c.browse_on(page, rng, time.monotonic() + 120)
            if followed:
                meta["links"] = followed
        return {"detail": url, "success": True, "meta": meta}


async def browse_on(ctx, page, rng: random.Random, deadline: float) -> int:
    """Follow 1-3 same-site links as the persona's habit says; returns how many were followed."""
    habits = ctx.session_habits()
    if rng.random() >= habits.browse_chance:
        return 0
    lam = max(0.1, habits.browse_mean - 1)
    count = 1 + min(MAX_BROWSE - 1, _poisson(rng, lam))
    visited = {normalize(page.url)}
    followed = 0
    for _ in range(count):
        if time.monotonic() > deadline:
            break
        hrefs = [link["h"] for link in await ctx.browser.links(page)
                 if not ctx.crawl.is_sensitive_shop_page(link["h"], link.get("t", ""))]
        cands = same_site_candidates(hrefs, page.url, visited, ctx.domain_blocklist.is_url_blocked,
                                     lambda t: ctx.query_blocklist.is_blocked(t, ctx.locale.tag))
        if not cands:
            break
        await asyncio.sleep(MIN_SAME_SITE_GAP + rng.lognormvariate(math.log(4.0), 0.6))
        href = pick_deeper(cands, rng)
        r = await ctx.browser.click(page, href)
        visited.add(normalize(href))
        if not r.ok:
            break
        ctx.crawl.learn(urlsplit(r.url).hostname or "", r.hosts)
        followed += 1
    return followed


def _poisson(rng: random.Random, lam: float) -> int:
    k, p, limit = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1
