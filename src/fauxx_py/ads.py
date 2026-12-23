"""What advertising shows the user: ads reported by the AdNauseam fork, kept for statistics (ours, not a Fauxx port).

Monitoring only: nothing here changes the decoys. Two series, never mixed: the user's own ads, and the ads the decoys were
shown, which tell whether advertisers believe the persona. The fork leaves private windows and page addresses out; a page
is known only by a salted hash of its domain, enough to count on how many different sites an advertiser appears.

- Category: the crawl lists when they agree (80%) on the advertiser's domain, otherwise naive Bayes over the English and
  Spanish query banks (words cut to 6 letters). Below MIN_CONFIDENCE an ad stays unclassified: a guess would look like data.
- RETARGETED: an advertiser seen on at least 3 different sites, the usual trace of a profile rather than of a page's topic.
- Kept a year (store.ADS_RETENTION_DAYS). Shares from fewer than MIN_SAMPLE classified ads are flagged as too few.
"""
from __future__ import annotations

import collections
import functools
import json
import math
import re
import time
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import assets
from .queries import CATEGORIES

MIN_CONFIDENCE = 0.7
SAME_DOMAIN = 0.8
RETARGETED = 3
MAX_LISTED = 30     # advertisers in the comparison
MIN_SAMPLE = 30
MAX_BATCH = 200
QUIET = 11 * 60  # two missed calls of the fork: Firefox is closed
WORD = re.compile(r"[^\W\d_]{3,}")
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?")
# Address of the ad server, when that is all we have: the network is known, the advertiser is not.
NETWORKS = {"tradedoubler.com": "Tradedoubler", "awin1.com": "Awin", "doubleclick.net": "Google", "googleadservices.com": "Google", "googlesyndication.com": "Google",
            "google.com": "Google", "bing.com": "Microsoft", "adnxs.com": "Microsoft Xandr", "facebook.com": "Meta",
            "criteo.com": "Criteo", "criteo.net": "Criteo", "taboola.com": "Taboola", "outbrain.com": "Outbrain",
            "amazon-adsystem.com": "Amazon", "smartadserver.com": "Equativ", "teads.tv": "Teads", "teads.com": "Teads",
            "adform.net": "Adform", "yahoo.com": "Yahoo", "duckduckgo.com": "DuckDuckGo", "adsrvr.org": "The Trade Desk"}


def fork_version(path: Path) -> str | None:
    """Version of the fork offered for download; None when there is no usable file."""
    try:
        return _version_in(path, path.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None


@functools.lru_cache(maxsize=1)
def _version_in(path: Path, modified: int) -> str:
    with zipfile.ZipFile(path) as package:
        return str(json.loads(package.read("manifest.json"))["version"])


def words(text: str) -> set[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", (text or "").lower()) if not unicodedata.combining(c))
    return {w[:6] for w in WORD.findall(plain)}


@functools.lru_cache(maxsize=1)
def _model() -> tuple[dict, dict]:
    totals, seen = collections.Counter(), collections.defaultdict(collections.Counter)
    for prefix in ("", "es/"):
        for category in CATEGORIES:
            for query in assets.load(f"query_banks/{prefix}{category.lower()}.json"):
                totals[category] += 1
                for word in words(query):
                    seen[word][category] += 1
    return totals, seen


@functools.lru_cache(maxsize=1)
def _domains() -> dict[str, str]:
    tags = collections.defaultdict(collections.Counter)
    for name in ("crawl_urls.json", "crawl_urls/es.json"):
        for entry in assets.load(name):
            tags[bare(urlsplit(entry["url"]).hostname or "")][entry["category"]] += 1
    return {host: c.most_common(1)[0][0] for host, c in tags.items()
            if c.most_common(1)[0][1] / sum(c.values()) >= SAME_DOMAIN}


def bare(host: str) -> str:
    return host.lower().removeprefix("www.")


def network_of(host: str) -> str | None:
    labels = host.split(".")
    return next((NETWORKS[d] for i in range(len(labels)) if (d := ".".join(labels[i:])) in NETWORKS), None)


def classify(host: str, text: str) -> str | None:
    if bare(host) in _domains():
        return _domains()[bare(host)]
    totals, seen = _model()
    known = [seen[w] for w in words(text) if w in seen]
    if not known:
        return None
    scores = {c: sum(math.log((k[c] + 0.05) / (n + 1.6)) for k in known) for c, n in totals.items()}
    best = max(scores, key=scores.get)
    return best if 1 / sum(math.exp(s - scores[best]) for s in scores.values()) >= MIN_CONFIDENCE else None


def clean(raw: dict, now: float) -> dict | None:
    """One reported ad, checked and classified; None when it is not usable."""
    if not isinstance(raw, dict) or not re.fullmatch(r"[0-9a-f]{24}", str(raw.get("id"))):
        return None
    host, via = (str(raw.get(k) or "").lower() for k in ("host", "via"))
    if not HOST.fullmatch(host) or (via and not HOST.fullmatch(via)):
        return None
    try:
        at = float(raw["found"]) / 1000
    except (KeyError, TypeError, ValueError):
        return None
    if not now - 3650 * 86400 < at < now + 86400:
        return None
    text = {k: str(raw.get(k) or "").strip()[:limit] for k, limit in (("title", 200), ("text", 300), ("path", 200))}
    site = str(raw.get("site") or "")
    network = network_of(via) or network_of(host)
    # an ad server's own address names no advertiser
    advertiser = None if network_of(host) and (not via or via == host) else bare(host)
    category = classify(advertiser or "", " ".join([text["title"], text["text"], re.sub(r"[-_/+.]+", " ", unquote(text["path"]))]))
    return {"id": raw["id"], "at": at, "kind": "text" if raw.get("kind") == "text" else "img", "advertiser": advertiser,
            "network": network, "title": text["title"], "text": text["text"], "path": text["path"],
            "site": site if re.fullmatch(r"[0-9a-f]{12}", site) else None, "clicked": bool(raw.get("clicked")), "category": category,
            "series": "decoys" if raw.get("decoy") is True else "user", "page_topic": None, "persona": None}


def shares(counts: dict[str, int]) -> dict[str, float]:
    total = sum(counts.values())
    return {c: n / total for c, n in counts.items()} if total else {}


def persona_fit(store, rows: list[dict], own: dict[str, float]) -> dict:
    """Do advertisers believe the persona? Among the decoys' ads that are not about their page's topic, how many are about the
    persona's interests, next to how common those same interests are in the user's own ads."""
    interests = {p["id"]: set(p["interests"]) for p in store.recent_personas(1000)}
    away = [r for r in rows if r["category"] and r["page_topic"] and r["category"] != r["page_topic"] and r["persona"] in interests]
    expected = [sum(own.get(c, 0) for c in interests[r["persona"]]) for r in away]
    return {"elsewhere": len(away), "matched": sum(r["category"] in interests[r["persona"]] for r in away),
            "own_share": sum(expected) / len(expected) if expected and own else None, "enough": len(away) >= MIN_SAMPLE}


def by_advertiser(rows: list[dict]) -> list[dict]:
    advertisers: dict[str, dict] = {}
    for r in rows:
        if r["advertiser"]:
            a = advertisers.setdefault(r["advertiser"], {"count": 0, "sites": set(), "categories": collections.Counter()})
            a["count"] += 1
            a["sites"].add(r["site"])
            a["categories"][r["category"]] += 1
    top = [{"advertiser": name, "count": a["count"], "sites": len(a["sites"] - {None}),
            "category": a["categories"].most_common(1)[0][0]} for name, a in advertisers.items()]
    return sorted(top, key=lambda a: (-a["sites"], -a["count"], a["advertiser"]))


def compare(store, days: int, now: float | None = None) -> dict:
    """The user's ads next to the decoys': the statistics of each, and one list of advertisers by their ads in both."""
    now = now or time.time()
    merged: dict[str, dict] = {}
    for series in ("user", "decoys"):
        for a in by_advertiser(store.ads(now - days * 86400, series=series)):
            m = merged.setdefault(a["advertiser"], {"advertiser": a["advertiser"], "category": None, "user": 0, "decoys": 0,
                                                    "user_sites": 0, "decoy_sites": 0})
            m["category"] = m["category"] or a["category"]
            m[series] = a["count"]
            m["user_sites" if series == "user" else "decoy_sites"] = a["sites"]
    both = sorted(merged.values(), key=lambda m: (-m["user"] - m["decoys"], m["advertiser"]))
    return {"user": stats(store, days, now), "decoys": stats(store, days, now, "decoys"), "advertisers": both[:MAX_LISTED]}


def stats(store, days: int, now: float | None = None, series: str = "user") -> dict:
    now = now or time.time()
    rows = store.ads(now - days * 86400, series=series)
    by_category = collections.Counter(r["category"] for r in rows if r["category"])
    top = by_advertiser(rows)
    per_day = collections.Counter(time.strftime("%Y-%m-%d", time.localtime(r["at"])) for r in rows)
    decoys = {c: n for c, n in store.decoy_categories(now - days * 86400).items() if c in CATEGORIES}
    fit = None
    if series == "decoys":
        mine = collections.Counter(r["category"] for r in store.ads(now - days * 86400) if r["category"])
        fit = persona_fit(store, rows, shares(mine))
    return {"days": days, "fit": fit, "total": len(rows), "clicked": sum(r["clicked"] for r in rows), "classified": sum(by_category.values()),
            "enough": sum(by_category.values()) >= MIN_SAMPLE, "advertisers": len(top),
            "retargeted": sum(a["sites"] >= RETARGETED for a in top), "top": top[:20],
            "networks": collections.Counter(r["network"] or "?" for r in rows).most_common(),
            "by_day": sorted(per_day.items()), "ads": shares(by_category), "decoys": shares(decoys)}
