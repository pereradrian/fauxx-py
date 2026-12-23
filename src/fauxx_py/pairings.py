"""The Firefoxes paired with this server: one key each, so each can be unpaired on its own (not a Fauxx port: ours).

Only the SHA-256 of a key is kept, and its first 12 digits name the pairing. The extension works out the same name from its
key and shows it to the dashboard page, which is how the page knows whether the Firefox it is open in is paired.
A code nobody has used yet is replaced by the next one.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

MAX = 20
WRITE_EVERY_S = 60


class Pairings:
    def __init__(self, store, setting: str, prefix: str = ""):
        self.store, self.setting, self.prefix, self.lock = store, setting, prefix, threading.Lock()

    def adopt(self, digest: str | None, seen: float | None, version: str | None = None) -> None:
        """The single key of earlier versions becomes the first pairing."""
        if digest and self.store.get(self.setting) is None:
            self.store.set(self.setting, [{"hash": digest, "added": seen or time.time(), "seen": seen, "version": version}])

    def _all(self) -> list[dict]:
        return self.store.get(self.setting) or []

    def add(self) -> str:
        key = self.prefix + secrets.token_urlsafe(32)
        entry = {"hash": hashlib.sha256(key.encode()).hexdigest(), "added": time.time(), "seen": None, "version": None}
        with self.lock:
            self.store.set(self.setting, [e for e in self._all() if e["seen"]][-(MAX - 1):] + [entry])
        return key

    def remove(self, id_: str | None = None) -> None:
        """One pairing, or all of them."""
        with self.lock:
            self.store.set(self.setting, [e for e in self._all() if id_ and e["hash"][:12] != id_])

    def find(self, authorization: str) -> str | None:
        """The name of the pairing whose key the Authorization header carries."""
        scheme, _, key = authorization.partition(" ")
        if scheme.lower() != "bearer" or not key.strip():
            return None
        digest = hashlib.sha256(key.strip().encode()).hexdigest()
        return next((e["hash"][:12] for e in self._all() if hmac.compare_digest(e["hash"], digest)), None)

    def mark(self, id_: str, version: str | None) -> None:
        now = time.time()
        with self.lock:
            entries = self._all()
            for e in entries:
                if e["hash"][:12] == id_ and (not e["seen"] or now - e["seen"] > WRITE_EVERY_S or e["version"] != version):
                    e["seen"], e["version"] = now, version
                    self.store.set(self.setting, entries)

    def list(self) -> list[dict]:
        return [{"id": e["hash"][:12], "added": e["added"], "seen": e["seen"], "version": e["version"]} for e in self._all()]
