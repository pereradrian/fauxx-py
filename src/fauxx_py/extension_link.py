"""The user's own Firefox as the decoy browser, through the fauxx-py extension (not a Fauxx port: ours).

The engine keeps every decision (topic, query, pacing, blocklists, backoff); the extension only loads the page it is told
to, in a hidden tab inside a container of its own, and reports the result. It presents Firefox exactly as it is: nothing
is faked, a bot check is reported and backed off from like in browser.py, and no captcha is solved.

- Link: Firefox always calls the server (long polling, up to POLL_S), so nothing listens on the user's computer.
- Pairing: the dashboard shows a random key once; only its SHA-256 hash is stored. A new key replaces the old one.
- Fail-closed: the server re-checks every navigation of the decoy tab (redirects and frames too) with the blocklist.
- A Firefox that went away raises LinkLost: the action fails without a strike against the site or the engine.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import itertools
import json
import secrets
import time
import zipfile
from pathlib import Path

from .browser import Load, classify

FOLDER = Path(__file__).parent / "extension"
POLL_S = 20.0
ALIVE_S = 30.0       # silent for longer than this: Firefox is closed or offline
COMMAND_S = 45.0     # the extension gives up on a page after 30 s, so an answer always comes before this
MAX_LINKS, MAX_HOSTS, MAX_TEXT, MAX_URL = 60, 400, 200, 4096
FAILURES = {"dns": "dead_host", "blocked": "blocked"}  # anything else the extension reports is transient
FIXED_TIME = (2026, 1, 1, 0, 0, 0)  # same sources, same file


class LinkLost(Exception):
    """The paired Firefox is not answering."""


class OtherFirefox(Exception):
    """A second Firefox uses the key while the first one is still connected."""


def manifest() -> dict:
    return json.loads((FOLDER / "manifest.json").read_text(encoding="utf-8"))


def package() -> bytes:
    """The extension as an .xpi (unsigned)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(p for p in FOLDER.rglob("*") if p.is_file()):
            entry = zipfile.ZipInfo(path.relative_to(FOLDER).as_posix(), FIXED_TIME)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            z.writestr(entry, path.read_bytes())
    return out.getvalue()


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def accepts(stored: str | None, authorization: str) -> bool:
    """Whether the Authorization header carries the key whose hash is `stored`."""
    scheme, _, key = authorization.partition(" ")
    return bool(stored and key) and scheme.lower() == "bearer" and hmac.compare_digest(_digest(key.strip()), stored)


def new_key(store, setting: str, prefix: str = "") -> str:
    key = prefix + secrets.token_urlsafe(32)
    store.set(setting, _digest(key))
    return key


class ExtensionLink:
    def __init__(self, store, on_connect=lambda: None, clock=time.monotonic):
        self.store, self.on_connect, self.clock = store, on_connect, clock
        self.client: str | None = None
        self.version: str | None = None
        self._seen: float | None = None
        self._ids = itertools.count(1)
        self._queue: list[dict] = []
        self._ready = asyncio.Event()
        self._waiter = 0
        self._pending: dict[int, asyncio.Future] = {}

    # pairing --------------------------------------------------------------------------------------------------
    def paired(self) -> bool:
        return bool(self.store.get("extension_key"))

    def pair(self) -> str:
        self._forget_client()
        return new_key(self.store, "extension_key")

    def unpair(self) -> None:
        self._forget_client()
        self.store.set("extension_key", None)

    def accepts(self, authorization: str) -> bool:
        return accepts(self.store.get("extension_key"), authorization)

    def _forget_client(self) -> None:
        self.client = self.version = self._seen = None
        self._queue.clear()
        self._waiter += 1  # a poll still waiting from the old pairing gets nothing
        self._ready.set()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(LinkLost("unpaired"))

    # what the extension calls -----------------------------------------------------------------------------------
    def connected(self) -> bool:
        return self._seen is not None and self.clock() - self._seen < ALIVE_S

    def touch(self, client: str, version: str | None = None) -> None:
        was = self.connected()
        if was and client != self.client:
            raise OtherFirefox
        self.client, self._seen = client, self.clock()
        self.version = version or self.version
        if not was:
            self.on_connect()

    async def next_command(self) -> dict | None:
        """The next command, or None after POLL_S. A newer poll replaces an older one whose connection may be dead."""
        self._waiter += 1
        me = self._waiter
        self._ready.set()  # lets the older poll go
        await asyncio.sleep(0)
        deadline = self.clock() + POLL_S
        while me == self._waiter:
            if self._queue:
                return self._queue.pop(0)
            self._ready.clear()
            left = deadline - self.clock()
            if left <= 0:
                break
            try:
                await asyncio.wait_for(self._ready.wait(), left)
            except asyncio.TimeoutError:
                break
        return None

    def result(self, command_id, value: dict) -> bool:
        future = self._pending.get(command_id)
        if future is None or future.done():
            return False
        future.set_result(value)
        return True

    # what the engine calls ------------------------------------------------------------------------------------
    async def ask(self, type_: str, **fields) -> dict:
        if not self.connected():
            raise LinkLost("Firefox is not connected")
        command = {"id": next(self._ids), "type": type_, **fields}
        future = asyncio.get_running_loop().create_future()
        self._pending[command["id"]] = future
        self._queue.append(command)
        self._ready.set()
        try:
            answer = await asyncio.wait_for(future, COMMAND_S)
        except asyncio.TimeoutError:
            raise LinkLost("Firefox did not answer") from None
        finally:
            self._pending.pop(command["id"], None)
            if command in self._queue:
                self._queue.remove(command)
        if answer.get("error") == "unavailable":  # no window open, containers switched off...
            raise LinkLost(str(answer.get("detail") or "Firefox could not open the decoy tab")[:200])
        return answer

    def status(self) -> dict:
        return {"paired": self.paired(), "connected": self.connected(), "version": self.version,
                "latest": manifest()["version"]}


class RemotePage:
    url = "about:blank"


class ExtensionBrowser:
    """The same interface as browser.Browser, carried out by the paired Firefox."""

    def __init__(self, link: ExtensionLink, blocklist, load_images: bool = True):
        self.link, self.blocklist, self.load_images = link, blocklist, load_images
        self._persona = ""
        self._page = RemotePage()
        self._open = False

    async def use_persona(self, persona_id: str) -> None:
        self._persona = persona_id

    async def page(self) -> RemotePage:
        return self._page

    async def _navigate(self, page: RemotePage, type_: str, url: str) -> Load:
        if self.blocklist.is_url_blocked(url):
            return Load(False, url, failure="blocked")
        self._open = True
        r = await self.link.ask(type_, url=url, persona=self._persona, images=self.load_images)
        hosts = [h for h in r.get("hosts") or [] if isinstance(h, str)][:MAX_HOSTS]
        final = str(r.get("url") or url)[:MAX_URL]
        if r.get("error"):
            return Load(False, final, None, FAILURES.get(r["error"], "transient"), hosts)
        status = r.get("status") if isinstance(r.get("status"), int) else None
        if self.blocklist.is_url_blocked(final):
            return Load(False, final, status, "blocked", hosts)
        page.url = final
        failure = classify(status, None)
        return Load(failure is None, final, status, failure, hosts)

    async def goto(self, page: RemotePage, url: str) -> Load:
        return await self._navigate(page, "goto", url)

    async def click(self, page: RemotePage, href: str) -> Load:
        return await self._navigate(page, "click", href)

    async def links(self, page: RemotePage) -> list[dict]:
        found = (await self.link.ask("links")).get("links") or []
        return [{"h": x["h"][:MAX_URL], "t": str(x.get("t") or "")[:MAX_TEXT]} for x in found[:MAX_LINKS]
                if isinstance(x, dict) and isinstance(x.get("h"), str)]

    async def finish(self) -> None:
        """Close the decoy tab after every action: it is the user's own Firefox, so nothing stays open in it."""
        if self._open:
            self._open = False
            self._page = RemotePage()
            try:
                await self.link.ask("close")
            except LinkLost:
                pass  # the extension also closes a tab left without orders

    async def close(self) -> None:
        await self.finish()
