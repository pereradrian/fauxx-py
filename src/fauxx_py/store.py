"""Local state in one SQLite file: settings, the action log, personas, ad-profile snapshots, URL/engine health and the
custom pool. Nothing leaves the machine."""
from __future__ import annotations

import json
import locale as _locale
import os
import sqlite3
import threading
import time
from pathlib import Path

INTENSITIES = {"low": 12, "medium": 60, "high": 200, "max": 500}
MODULES = ["search", "ad_pollution", "cookie_saturation", "dns_noise"]
ENGINES = ["google", "bing", "duckduckgo", "yahoo", "yandex"]
MIN_ACTIVE_ENGINES = 2
BROWSERS = ["builtin", "firefox"]  # Playwright's Chromium, or the user's Firefox (extension_link.py)
LOG_RETENTION_CHOICES = [1, 3, 7, 14, 30, 90]
IMPORT_MAX_AGE_DAYS = 90
ADS_RETENTION_DAYS = 365
THEMES = ["system", "light", "dark"]
UI_LANGUAGES = ["system", "en", "es", "fr", "ru"]


def system_language() -> str:
    """The noise language defaults to the system's, as Fauxx follows the phone's (FAUXX_LOCALE overrides it)."""
    tag = (os.environ.get("FAUXX_LOCALE") or (_locale.getlocale()[0] or "en"))[:2].lower()
    return tag if tag in ("en", "es", "fr", "ru") else "en"


DNS_DEFAULTS = {"mode": "system", "doh_provider": "quad9", "doh_url": "", "doh_ip": "", "skip_cert_check": False,
                "plain_server": "", "route_noise": False, "strict": False}

DEFAULTS = {
    "running": True,
    "intensity": "medium",
    "active_hours": [7, 23],
    "locale": system_language(),
    "ui_language": "system",
    "theme": "system",
    "log_retention_days": 7,
    "load_images": True,  # Fauxx defaults to off to save phone data; a desktop has no such cap and pixel trackers need images
    "browser": "builtin",
    "accept_cookies": False,  # accept the cookie banners of decoy pages (Firefox extension only)
    "modules": {m: True for m in MODULES},
    "engines": {e: True for e in ENGINES},
    "layers": {"self_report": True, "ad_import": True, "personas": True},
    "adversarial": False,
    "profile": None,
    "custom_pool": {"searches": [], "sites": []},
    "dns": DNS_DEFAULTS,
    "consented": False,
    "onboarded": False,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY, at REAL NOT NULL, type TEXT NOT NULL, category TEXT,
    detail TEXT, success INTEGER NOT NULL, meta TEXT);
CREATE INDEX IF NOT EXISTS actions_at ON actions(at);
CREATE TABLE IF NOT EXISTS personas (id TEXT PRIMARY KEY, data TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS health (key TEXT PRIMARY KEY, kind TEXT, strikes INTEGER, last_failure REAL, until REAL);
CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY, platform TEXT NOT NULL, series TEXT NOT NULL,
    at REAL NOT NULL, categories TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ads (id TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT, advertiser TEXT, network TEXT, title TEXT,
    text TEXT, path TEXT, site TEXT, clicked INTEGER NOT NULL, category TEXT,
    series TEXT NOT NULL DEFAULT 'user', page_topic TEXT, persona TEXT);
CREATE INDEX IF NOT EXISTS ads_at ON ads(at);
"""


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self._migrate_imports()
        have = {r[1] for r in self._read("PRAGMA table_info(ads)")}
        for column in ("series TEXT NOT NULL DEFAULT 'user'", "page_topic TEXT", "persona TEXT"):
            if column.split()[0] not in have:  # the first version of the table knew only the user's ads
                self.db.execute(f"ALTER TABLE ads ADD COLUMN {column}")
        # until 2026-12-23 pairing again stored every ad a second time
        self.db.execute("DELETE FROM ads WHERE series='user' AND rowid NOT IN (SELECT MAX(rowid) FROM ads WHERE series='user' "
                        "GROUP BY at,kind,advertiser,path,title,text)")

    def _read(self, sql: str, args=()) -> list[tuple]:
        """Every read goes through the lock: requests run in several threads on this one connection, and two running the
        same statement at once mix up their rows."""
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def _first(self, sql: str, args=()) -> tuple | None:
        return next(iter(self._read(sql, args)), None)

    def _migrate_imports(self) -> None:
        """Version 0.1.0 kept the import as a setting; it becomes the first snapshot."""
        old = self._first("SELECT value FROM settings WHERE key='imported'")
        if old:
            for platform, cats in (json.loads(old[0]) or {}).items():
                self.add_snapshot(platform, "POISONED", cats)
            self.db.execute("DELETE FROM settings WHERE key='imported'")

    # settings -------------------------------------------------------------------------------------------------
    def get(self, key: str):
        row = self._first("SELECT value FROM settings WHERE key=?", (key,))
        if row is None:
            return json.loads(json.dumps(DEFAULTS.get(key)))
        value = json.loads(row[0])
        default = DEFAULTS.get(key)
        if isinstance(default, dict) and isinstance(value, dict):
            return {**json.loads(json.dumps(default)), **value}  # a setting added later keeps its default
        return value

    def set(self, key: str, value) -> None:
        with self.lock:
            self.db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, json.dumps(value)))

    def settings(self) -> dict:
        return {k: self.get(k) for k in DEFAULTS}

    def install_seed(self) -> int:
        seed = self.get("install_seed")
        if seed is None:
            import secrets
            seed = secrets.randbits(63)
            self.set("install_seed", seed)
        return int(seed)

    # actions --------------------------------------------------------------------------------------------------
    def log(self, type_: str, category: str | None, detail: str, success: bool, meta: dict | None = None,
            at: float | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO actions(at,type,category,detail,success,meta) VALUES(?,?,?,?,?,?)",
                            (at or time.time(), type_, category, detail, int(success), json.dumps(meta or {})))

    def recent(self, limit: int = 50, type_: str | None = None, category: str | None = None,
               success: bool | None = None) -> list[dict]:
        sql, args = "SELECT at,type,category,detail,success,meta FROM actions WHERE 1=1", []
        if type_:
            sql, args = sql + " AND type=?", args + [type_]
        if category:
            sql, args = sql + " AND category=?", args + [category]
        if success is not None:
            sql, args = sql + " AND success=?", args + [int(success)]
        rows = self._read(sql + " ORDER BY id DESC LIMIT ?", args + [limit])
        return [{"at": r[0], "type": r[1], "category": r[2], "detail": r[3], "success": bool(r[4]),
                 "meta": json.loads(r[5] or "{}")} for r in rows]

    def count_since(self, since: float) -> int:
        return self._read("SELECT COUNT(*) FROM actions WHERE at>=?", (since,))[0][0]

    def times_since(self, since: float) -> list[float]:
        return [r[0] for r in self._read("SELECT at FROM actions WHERE at>=? ORDER BY at", (since,))]

    def summary(self, since: float) -> dict:
        out: dict = {"by_type": {}, "by_category": {}, "failed": 0}
        for t, c, s in self._read("SELECT type,category,success FROM actions WHERE at>=?", (since,)):
            out["by_type"][t] = out["by_type"].get(t, 0) + 1
            if c:
                out["by_category"][c] = out["by_category"].get(c, 0) + 1
            out["failed"] += 0 if s else 1
        return out

    def prune(self, now: float | None = None) -> None:
        days = int(self.get("log_retention_days") or 7)
        with self.lock:
            self.db.execute("DELETE FROM actions WHERE at<?", ((now or time.time()) - days * 86400,))
            self.db.execute("DELETE FROM ads WHERE at<?", ((now or time.time()) - ADS_RETENTION_DAYS * 86400,))

    def decoy_categories(self, since: float) -> dict[str, int]:
        return dict(self._read("SELECT category,COUNT(*) FROM actions WHERE at>=? AND success=1 AND category IS NOT NULL "
                               "GROUP BY category", (since,)))

    # ads the user was shown (ads.py) ----------------------------------------------------------------------------
    AD_FIELDS = ("id", "at", "kind", "advertiser", "network", "title", "text", "path", "site", "clicked", "category",
                 "series", "page_topic", "persona")

    def add_ads(self, ads: list[dict]) -> None:
        """A repeated id replaces the ad: the fork reports it again once it knows where the click ends. So does the same ad under
        another id: a new installation, or a backup restored in it, sends its whole collection again."""
        with self.lock:
            self.db.executemany("DELETE FROM ads WHERE series='user' AND at=? AND kind IS ? AND advertiser IS ? AND path IS ? "
                                "AND title IS ? AND text IS ? AND id<>?",
                                [tuple(ad[f] for f in ("at", "kind", "advertiser", "path", "title", "text", "id"))
                                 for ad in ads if ad["series"] == "user"])
            self.db.executemany(f"INSERT OR REPLACE INTO ads({','.join(self.AD_FIELDS)}) VALUES({','.join('?' * len(self.AD_FIELDS))})",
                                [tuple(ad[f] for f in self.AD_FIELDS) for ad in ads])

    def ads(self, since: float = 0, limit: int = -1, series: str = "user") -> list[dict]:
        rows = self._read(f"SELECT {','.join(self.AD_FIELDS)} FROM ads WHERE at>=? AND series=? "
                          "ORDER BY at DESC LIMIT ?", (since, series, limit))
        return [dict(zip(self.AD_FIELDS, r), clicked=bool(r[9])) for r in rows]

    # personas -------------------------------------------------------------------------------------------------
    def active_persona(self) -> dict | None:
        row = self._first("SELECT data FROM personas WHERE active=1")
        return json.loads(row[0]) if row else None

    def previous_persona(self) -> dict | None:
        """The persona before the active one (it keeps serving channels whose adoption lag has not elapsed)."""
        row = self._first("SELECT data FROM personas WHERE active=0 ORDER BY json_extract(data,'$.created_at') DESC "
                          "LIMIT 1")
        return json.loads(row[0]) if row else None

    def recent_personas(self, limit: int = 4) -> list[dict]:
        return [json.loads(r[0]) for r in self._read(
            "SELECT data FROM personas ORDER BY json_extract(data,'$.created_at') DESC LIMIT ?", (limit,))]

    def activate_persona(self, persona: dict) -> None:
        with self.lock:
            self.db.execute("UPDATE personas SET active=0")
            self.db.execute("INSERT OR REPLACE INTO personas(id,data,active) VALUES(?,?,1)", (persona["id"], json.dumps(persona)))

    # ad-profile snapshots (Layer 2) --------------------------------------------------------------------------
    def add_snapshot(self, platform: str, series: str, categories: list[str], at: float | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO snapshots(platform,series,at,categories) VALUES(?,?,?,?)",
                            (platform, series, at or time.time(), json.dumps(sorted(set(categories)))))

    def snapshots(self) -> list[dict]:
        return [{"platform": r[0], "series": r[1], "at": r[2], "categories": json.loads(r[3])}
                for r in self._read("SELECT platform,series,at,categories FROM snapshots ORDER BY at")]

    def imported(self, now: float | None = None) -> dict[str, list[str]]:
        """Each platform's latest POISONED import, ignoring any older than IMPORT_MAX_AGE_DAYS."""
        now = now or time.time()
        out: dict[str, tuple[float, list[str]]] = {}
        for s in self.snapshots():
            if s["series"] == "POISONED" and now - s["at"] <= IMPORT_MAX_AGE_DAYS * 86400:
                if s["platform"] not in out or s["at"] >= out[s["platform"]][0]:
                    out[s["platform"]] = (s["at"], s["categories"])
        return {p: v[1] for p, v in out.items()}

    def last_import_at(self) -> float | None:
        row = self._first("SELECT MAX(at) FROM snapshots")
        return row[0]

    def clear_snapshots(self) -> None:
        with self.lock:
            self.db.execute("DELETE FROM snapshots")

    # health ---------------------------------------------------------------------------------------------------
    def health(self) -> dict[str, dict]:
        return {r[0]: {"kind": r[1], "strikes": r[2], "last_failure": r[3], "until": r[4]}
                for r in self._read("SELECT key,kind,strikes,last_failure,until FROM health")}

    def put_health(self, key: str, record: dict | None) -> None:
        with self.lock:
            if record is None:
                self.db.execute("DELETE FROM health WHERE key=?", (key,))
            else:
                self.db.execute("INSERT OR REPLACE INTO health VALUES(?,?,?,?,?)",
                                (key, record["kind"], record["strikes"], record["last_failure"], record["until"]))

    # clear everything the user entered or the engine learned (keeps preferences) ------------------------------
    def clear_all_data(self) -> None:
        with self.lock:
            for table in ("actions", "personas", "health", "snapshots", "ads"):
                self.db.execute(f"DELETE FROM {table}")
            self.db.execute("DELETE FROM settings WHERE key IN ('profile','custom_pool','consented','onboarded')")
