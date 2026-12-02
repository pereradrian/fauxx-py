"""Exporting the action log (Fauxx LogScrubber). A scrubbed export is safe to attach to a bug report: search queries
are reduced to a word count, and anything that identifies you or your resolver is redacted."""
from __future__ import annotations

import datetime as dt
import re

REDACTED = "[REDACTED]"
PATTERNS = [
    re.compile(r"(?i)(age_range|gender|profession|region|interests|custom_interests)\s*[=:]\s*\S+"),
    re.compile(r"(?i)(persona|archetype)\s*[=:]\s*[^\n,}\]]+"),
    re.compile(r"(?i)(doh_url|doh_ip|plain_server)\s*[=:]\s*[^\s,)}\]]+"),
    re.compile(r"(?i)https://(dns\.nextdns\.io|dns\.controld\.com)/[^\s,)}\]]+"),
    re.compile(r"(?i)https://[^\s/]+/dns-query/[^\s,)}\]]+"),
    re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"),
    re.compile(r"\b(\+?1?[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
]
SEARCH_DETAIL = re.compile(r"^(\[[^\]]*\] )(.*)( · via \S+)$")


def scrub_detail(detail: str, type_: str = "") -> str:
    m = SEARCH_DETAIL.match(detail or "")
    if m:  # keep the category and the engine, never what was searched
        words = len([w for w in m.group(2).split() if w])
        detail = f"{m.group(1)}[{words} words]{m.group(3)}"
    for p in PATTERNS:
        detail = p.sub(REDACTED, detail)
    return detail


def render(rows: list[dict], scrub: bool = True, version: str = "") -> str:
    lines = [f"fauxx-py {version} action log, exported {dt.datetime.now().isoformat(timespec='seconds')}"
             f"{' (scrubbed)' if scrub else ''}", ""]
    for r in reversed(rows):
        detail = scrub_detail(r["detail"], r["type"]) if scrub else r["detail"]
        meta = {k: v for k, v in (r.get("meta") or {}).items() if k != "module"}
        extra = " " + " ".join(f"{k}={v}" for k, v in meta.items()) if meta else ""
        stamp = dt.datetime.fromtimestamp(r["at"]).isoformat(sep=" ", timespec="seconds")
        lines.append(f"{stamp}  {r['type']:<14} {'ok  ' if r['success'] else 'FAIL'} {r.get('category') or '-':<20} "
                     f"{detail}{extra}")
    return "\n".join(lines) + "\n"
