"""Layer 2 ad-profile import (Fauxx importers): the user hands over what the platforms already think they like, and
the decoys steer away from it. Nothing logs in to or contacts the platforms; only the given file or text is read.

Accepted: text pasted from Google My Ad Center, a Google Takeout ZIP/JSON (My Ad Center or My Activity/Ads) and a
Facebook "Download Your Information" ZIP/JSON (other_categories_used_to_reach_you.json or ads_interests.json).
"""
from __future__ import annotations

import io
import json
import re
import zipfile

from . import assets
from .queries import CATEGORIES

SEPARATORS = re.compile(r"[\n\r\t,;•·]+")
LIST_MARKER = re.compile(r"^(?:[-*–]+|\d{1,3}[.)])\s+")
MAX_LINE = 80
MAX_LINES = 2000


def map_topic(topic: str) -> str | None:
    """A platform topic to a Fauxx category: the bundled map, then the category's own name, then a contained key."""
    table = {k.lower(): v for k, v in assets.load("platform_category_map.json").items()}
    t = topic.strip().lower()
    if not t:
        return None
    if t in table:
        return table[t]
    name = t.upper().replace(" ", "_").replace("&", "AND")
    if name in CATEGORIES:
        return name
    for key in sorted(table, key=len, reverse=True):
        if len(key) >= 4 and re.search(rf"\b{re.escape(key)}\b", t):
            return table[key]
    return None


def parse_lines(text: str) -> list[str]:
    seen, out = set(), []
    for raw in SEPARATORS.split(text or "")[:MAX_LINES]:
        line = LIST_MARKER.sub("", raw.strip()).strip()
        if line and len(line) <= MAX_LINE and line.lower() not in seen:
            seen.add(line.lower())
            out.append(line)
    return out


def from_text(text: str) -> list[str]:
    return sorted({c for c in map(map_topic, parse_lines(text)) if c})


def _google_topics(data) -> list[str]:
    out = []
    if isinstance(data, dict):
        for item in data.get("interests", []) or []:
            if isinstance(item, dict):
                out.append(str(item.get("category") or item.get("name") or ""))
        out += [str(t) for t in data.get("advertisingTopics", []) or []]
    elif isinstance(data, list):
        for record in data:
            for d in (record or {}).get("details", []) if isinstance(record, dict) else []:
                if isinstance(d, dict) and d.get("name") == "Ad Targeting" and d.get("title"):
                    out.append(str(d["title"]))
    return [t for t in out if t]


def _facebook_topics(data) -> list[str]:
    out = []
    if isinstance(data, dict):
        for lv in data.get("label_values", []) or []:
            for v in (lv or {}).get("vec", []) or []:
                if isinstance(v, dict) and v.get("value"):
                    out.append(str(v["value"]))
        out += [str(t) for t in (data.get("topics_v2") or data.get("ads_interests") or [])]
    elif isinstance(data, list):
        out += [str(i.get("name") or i.get("value") or "") for i in data if isinstance(i, dict)]
    return [t for t in out if t]


GOOGLE_FILES = ("myadcenter.json", "ads/myactivity.json")
FACEBOOK_FILES = ("other_categories_used_to_reach_you.json", "ads_interests.json")


def from_file(name: str, content: bytes) -> tuple[str, list[str]]:
    """(platform, categories) from an uploaded export; ValueError naming the expected files when none is found."""
    docs: list[tuple[str, object]] = []
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            for entry in z.namelist():
                low = entry.lower().replace("\\", "/")
                if low.endswith(GOOGLE_FILES + FACEBOOK_FILES):
                    with z.open(entry) as f:
                        docs.append((low, json.load(f)))
    else:
        docs.append((name.lower(), json.loads(content.decode("utf-8-sig"))))
    for path, data in docs:
        facebook = path.endswith(FACEBOOK_FILES) or (isinstance(data, dict) and ("label_values" in data or "topics_v2" in data))
        topics = _facebook_topics(data) if facebook else _google_topics(data)
        cats = sorted({c for c in map(map_topic, topics) if c})
        if cats:
            return ("facebook" if facebook else "google"), cats
    raise ValueError("No ad interests found. Expected Takeout 'My Ad Center/MyAdCenter.json' or 'My Activity/Ads/"
                     "MyActivity.json', or Facebook 'other_categories_used_to_reach_you.json' / 'ads_interests.json'.")
