"""Your own searches and sites (Fauxx CustomPoolValidator and CustomPoolMixer): local news sites, searches in your
language. Each entry is validated and re-checked at dispatch, because a blocklist can grow after an entry was stored.

Searches: at most 200 characters, no control or bidi characters, internal whitespace collapsed, and never matching the
harmful-query blocklist (in any language). Sites: http(s) only (a bare `example.com` is read as https), no user info,
no IP addresses, `localhost`, single-label names or private-network suffixes (the decoy browser must never be pointed
at your router or NAS), the fragment dropped and the host lowercased, and never on the domain blocklist.

Share of actions drawn from each pool: 5% per entry, at most 30% (reached at 6 entries).
"""
from __future__ import annotations

import ipaddress
import random
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

MAX_ENTRIES = 200
MAX_QUERY_LENGTH = 200
MAX_URL_LENGTH = 500
SHARE_PER_ENTRY, MAX_SHARE = 0.05, 0.30
CONTROL_CHARS = re.compile("[\\x00-\\x1f\\x7f-\\x9f‪-‮⁦-⁩]")
WHITESPACE = re.compile(r"[\s  -     　]+")
SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
HOST_CHARS = re.compile(r"^[a-z0-9.-]+$")
LOCAL_SUFFIXES = (".lan", ".local", ".localhost", ".home.arpa", ".internal", ".intranet", ".corp", ".home",
                  ".localdomain", ".test", ".example", ".invalid", ".onion")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


class Rejected(ValueError):
    """Why a line was not added; `reason` is a stable key the dashboard translates."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def validate_query(raw: str, is_blocked) -> str:
    text = WHITESPACE.sub(" ", (raw or "").strip())
    if not text:
        raise Rejected("blank")
    if CONTROL_CHARS.search(raw or ""):
        raise Rejected("control")
    text = unicodedata.normalize("NFC", text)
    if len(text) > MAX_QUERY_LENGTH:
        raise Rejected("too_long")
    if is_blocked(text):
        raise Rejected("blocked")
    return text


def validate_url(raw: str, is_blocked) -> str:
    text = (raw or "").strip()
    if not text:
        raise Rejected("blank")
    if CONTROL_CHARS.search(text) or " " in text:
        raise Rejected("control")
    if len(text) > MAX_URL_LENGTH:
        raise Rejected("too_long")
    if not SCHEME.match(text):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        raise Rejected("not_a_url") from None
    if parts.scheme not in ("http", "https") or not host:
        raise Rejected("not_a_url")
    if parts.username or parts.password:
        raise Rejected("credentials")
    if _is_ip(host):
        raise Rejected("local_host")
    if "." not in host or not HOST_CHARS.match(host) or host.endswith(LOCAL_SUFFIXES) or host == "localhost":
        raise Rejected("local_host")
    netloc = host + (f":{port}" if port else "")
    url = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    if is_blocked(url):
        raise Rejected("blocked")
    return url


def is_dispatchable_url(url: str) -> bool:
    """Dispatch-time re-check of a stored site; fails closed."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
            return False
        if _is_ip(host):
            return False
        return "." in host and not host.endswith(LOCAL_SUFFIXES) and host != "localhost"
    except ValueError:
        return False


def add_lines(pool: list[str], text: str, validate) -> tuple[list[str], list[dict]]:
    """(new pool, per-line results) for one paste; duplicates and a full pool are rejected, blank lines skipped."""
    out, results = list(pool), []
    seen = {e.lower() for e in out}
    for raw in (text or "").splitlines()[:MAX_ENTRIES]:
        if not raw.strip():
            continue
        try:
            value = validate(raw)
            if value.lower() in seen:
                raise Rejected("duplicate")
            if len(out) >= MAX_ENTRIES:
                raise Rejected("full")
            out.append(value)
            seen.add(value.lower())
            results.append({"line": raw, "ok": True, "value": value})
        except Rejected as e:
            results.append({"line": raw, "ok": False, "reason": e.reason})
    return out, results


def share(entry_count: int) -> float:
    return 0.0 if entry_count <= 0 else min(MAX_SHARE, SHARE_PER_ENTRY * entry_count)


def draw_custom(entry_count: int, rng: random.Random) -> bool:
    """Whether this action draws from the custom pool; consumes no randomness when the pool is empty."""
    s = share(entry_count)
    return s > 0 and rng.random() < s
