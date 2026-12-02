"""Safety gates ported from Fauxx: query content (QueryBlocklist) and URL destinations (DomainBlocklist).

Query blocklist, two classes (see assets/harmful_queries.json):
- class A: content whose mere presence in a profile could draw criminal attention; never dispatched.
- self-signal: benign for a real searcher (a crisis line) but a false first-person distress flag as noise.
Fail-closed: when a locale's file is missing or broken every query in that locale is blocked.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from . import assets


class QueryBlocklist:
    def __init__(self):
        self._cache: dict[str, tuple[list[str], list[re.Pattern]] | None] = {}

    def _rules(self, tag: str):
        if tag not in self._cache:
            try:
                data = assets.localized("harmful_queries", tag)
                terms = [t.lower() for t in data.get("class_a_terms", []) + data.get("self_signal_terms", [])]
                regexes = [re.compile(p, re.IGNORECASE) for p in data.get("regex_patterns", [])]
                self._cache[tag] = (terms, regexes)
            except (OSError, ValueError, re.error):
                self._cache[tag] = None
        return self._cache[tag]

    def load_failed(self, tag: str) -> bool:
        return self._rules(tag) is None

    def is_blocked(self, query: str, tag: str) -> bool:
        rules = self._rules(tag)
        if rules is None:
            return True
        text = query.lower()
        terms, regexes = rules
        return any(t in text for t in terms) or any(r.search(query) for r in regexes)

    def is_blocked_any_locale(self, query: str) -> bool:
        return any(self.is_blocked(query, tag) for tag in assets.LOCALES)


class DomainBlocklist:
    """Hard-coded destinations never loaded: private/metadata addresses, crisis lines and other named domains."""

    def __init__(self):
        data = assets.load("blocklist.json")
        self.domains = {d.lower().strip("[]") for d in data.get("domains", [])}
        self.patterns = [re.compile(p, re.IGNORECASE) for p in data.get("patterns", [])]

    def is_blocked_host(self, host: str) -> bool:
        host = (host or "").lower().strip("[]").rstrip(".")
        if not host:
            return True
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global:
                return True
        except ValueError:
            pass
        labels = host.split(".")
        if any(".".join(labels[i:]) in self.domains for i in range(len(labels))):
            return True
        return any(p.search(host) for p in self.patterns)

    def is_url_blocked(self, url: str) -> bool:
        """Fails closed on anything that is not a parseable http(s) URL."""
        try:
            parts = urlsplit(url)
        except ValueError:
            return True
        if parts.scheme not in ("http", "https"):
            return True
        return self.is_blocked_host(parts.hostname or "")
