"""Backoff after failures (Fauxx UrlHealth, issue #353). Hitting the same challenge page again and again is what a
bot does and is visible to the site, so a bot check holds the engine or domain back instead of retrying it.

- Search engine bot check (Google /sorry, a 429): held from the FIRST hit, 1 h, 6 h, 1 day, then 3 days. A CAPTCHA
  covers the whole home IP, so the user's own searches would meet it too.
- Site bot wall / refusal (403, 429, challenge): nothing the first time, then 6 h, 1 day, 3 days.
- Transient (timeout, reset, 5xx): nothing, then 1 h, 6 h, 1 day, 3 days.
- Dead URL (404/410): 30 days; dead domain (NXDOMAIN) from the second failure.
A success forgets the record; strikes more than 7 days apart start over.
"""
from __future__ import annotations

import time

HOUR, DAY = 3600, 86400
DEAD_SUPPRESS = 30 * DAY
STRIKE_WINDOW = 7 * DAY


def hold_seconds(kind: str, strikes: int) -> float:
    if kind == "dead_url":
        return DEAD_SUPPRESS
    if kind == "dead_host":
        return DEAD_SUPPRESS if strikes >= 2 else 0
    if kind == "search_bot_wall":
        return [HOUR, 6 * HOUR, DAY][strikes - 1] if strikes <= 3 else 3 * DAY
    if kind == "bot_wall":
        return [0, 6 * HOUR, DAY][strikes - 1] if strikes <= 3 else 3 * DAY
    return [0, HOUR, 6 * HOUR, DAY][strikes - 1] if strikes <= 4 else 3 * DAY


def engine_key(engine: str) -> str:
    return f"s:{engine.lower()}"


def domain_key(domain: str) -> str:
    d = domain.lower()
    return f"d:{d[4:] if d.startswith('www.') else d}"


def url_key(url: str) -> str:
    return f"u:{url}"


class Health:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock

    def held(self, key: str) -> bool:
        rec = self.store.health().get(key)
        return bool(rec and rec["until"] and rec["until"] > self.clock())

    def failure(self, key: str, kind: str) -> float:
        now = self.clock()
        prev = self.store.health().get(key)
        strikes = prev["strikes"] + 1 if prev and now - (prev["last_failure"] or 0) <= STRIKE_WINDOW else 1
        until = max(now + hold_seconds(kind, strikes), (prev or {}).get("until") or 0)
        self.store.put_health(key, {"kind": kind, "strikes": strikes, "last_failure": now, "until": until})
        return until

    def success(self, key: str) -> None:
        if key in self.store.health():
            self.store.put_health(key, None)

    def holds(self) -> dict[str, float]:
        now = self.clock()
        return {k: r["until"] for k, r in self.store.health().items() if r["until"] and r["until"] > now}
