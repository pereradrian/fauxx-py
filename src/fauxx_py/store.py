"""Local state in one SQLite file: settings, the action log, personas, URL/engine health and the imported profile.
Nothing leaves the machine."""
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
RETENTION_DAYS = 30


def system_language() -> str:
    """The noise language defaults to the system's, as Fauxx follows the phone's (FAUXX_LOCALE overrides it)."""
    tag = (os.environ.get("FAUXX_LOCALE") or (_locale.getlocale()[0] or "en"))[:2].lower()
    return tag if tag in ("en", "es", "fr", "ru") else "en"


DEFAULTS = {
    "running": True,
    "intensity": "medium",
    "active_hours": [7, 23],
    "locale": system_language(),
    "modules": {m: True for m in MODULES},
    "engines": {e: True for e in ["google", "bing", "duckduckgo", "yahoo", "yandex"]},
    "layers": {"self_report": True, "ad_import": True, "personas": True},
    "profile": None,
    "imported": {},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY, at REAL NOT NULL, type TEXT NOT NULL, category TEXT,
    detail TEXT, success INTEGER NOT NULL, meta TEXT);
CREATE INDEX IF NOT EXISTS actions_at ON actions(at);
CREATE TABLE IF NOT EXISTS personas (id TEXT PRIMARY KEY, data TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS health (key TEXT PRIMARY KEY, kind TEXT, strikes INTEGER, last_failure REAL, until REAL);
"""


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    # settings -------------------------------------------------------------------------------------------------
    def get(self, key: str):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return json.loads(json.dumps(DEFAULTS.get(key)))
        return json.loads(row[0])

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

    def recent(self, limit: int = 50) -> list[dict]:
        rows = self.db.execute("SELECT at,type,category,detail,success,meta FROM actions ORDER BY id DESC LIMIT ?",
                               (limit,)).fetchall()
        return [{"at": r[0], "type": r[1], "category": r[2], "detail": r[3], "success": bool(r[4]),
                 "meta": json.loads(r[5] or "{}")} for r in rows]

    def count_since(self, since: float) -> int:
        return self.db.execute("SELECT COUNT(*) FROM actions WHERE at>=?", (since,)).fetchone()[0]

    def times_since(self, since: float) -> list[float]:
        return [r[0] for r in self.db.execute("SELECT at FROM actions WHERE at>=? ORDER BY at", (since,))]

    def summary(self, since: float) -> dict:
        out: dict = {"by_type": {}, "by_category": {}, "failed": 0}
        for t, c, s in self.db.execute("SELECT type,category,success FROM actions WHERE at>=?", (since,)):
            out["by_type"][t] = out["by_type"].get(t, 0) + 1
            if c:
                out["by_category"][c] = out["by_category"].get(c, 0) + 1
            out["failed"] += 0 if s else 1
        return out

    def prune(self, now: float | None = None) -> None:
        with self.lock:
            self.db.execute("DELETE FROM actions WHERE at<?", ((now or time.time()) - RETENTION_DAYS * 86400,))

    # personas -------------------------------------------------------------------------------------------------
    def active_persona(self) -> dict | None:
        row = self.db.execute("SELECT data FROM personas WHERE active=1").fetchone()
        return json.loads(row[0]) if row else None

    def recent_personas(self, limit: int = 4) -> list[dict]:
        return [json.loads(r[0]) for r in self.db.execute(
            "SELECT data FROM personas ORDER BY json_extract(data,'$.created_at') DESC LIMIT ?", (limit,))]

    def activate_persona(self, persona: dict) -> None:
        with self.lock:
            self.db.execute("UPDATE personas SET active=0")
            self.db.execute("INSERT OR REPLACE INTO personas(id,data,active) VALUES(?,?,1)", (persona["id"], json.dumps(persona)))

    # health ---------------------------------------------------------------------------------------------------
    def health(self) -> dict[str, dict]:
        return {r[0]: {"kind": r[1], "strikes": r[2], "last_failure": r[3], "until": r[4]}
                for r in self.db.execute("SELECT key,kind,strikes,last_failure,until FROM health")}

    def put_health(self, key: str, record: dict | None) -> None:
        with self.lock:
            if record is None:
                self.db.execute("DELETE FROM health WHERE key=?", (key,))
            else:
                self.db.execute("INSERT OR REPLACE INTO health VALUES(?,?,?,?,?)",
                                (key, record["kind"], record["strikes"], record["last_failure"], record["until"]))
