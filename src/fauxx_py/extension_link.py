"""The user's own Firefox as the decoy browser, through the fauxx-py extension (not a Fauxx port: ours).

The engine keeps every decision (topic, query, pacing, blocklists, backoff); the extension only loads the page it is told
to, in a hidden tab inside a container of its own, and reports the result. It presents Firefox exactly as it is: nothing
is faked, a bot check is reported and backed off from like in browser.py, and no captcha is solved.

- Link: Firefox always calls the server (long polling, up to POLL_S), so nothing listens on the user's computer.
- Pairing: each Firefox has a key of its own (pairings.py). One loads the pages, so a persona's cookies stay together; the
  others wait and one takes over when it goes away.
- Fail-closed: the server re-checks every navigation of the decoy tab (redirects and frames too) with the blocklist.
- A Firefox that went away raises LinkLost: the action fails without a strike against the site or the engine.
"""
from __future__ import annotations

import asyncio
import io
import itertools
import json
import time
import zipfile
from pathlib import Path

from .browser import Load, classify
from .pairings import Pairings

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


class Client:
    """One paired Firefox that has called since the server started."""

    def __init__(self):
        self.name: str | None = None      # the extension's own random name: a copied profile shares the key, not this
        self.version: str | None = None
        self.seen: float | None = None
        self.waiter = 0
        self.queue: list[dict] = []
        self.ready = asyncio.Event()
        self.pending: dict[int, asyncio.Future] = {}


class ExtensionLink:
    def __init__(self, store, on_connect=lambda: None, clock=time.monotonic):
        self.on_connect, self.clock = on_connect, clock
        self.pairings = Pairings(store, "firefoxes")
        self.pairings.adopt(store.get("extension_key"), time.time())
        self.clients: dict[str, Client] = {}
        self.active: str | None = None    # the Firefox that loads the pages, until it goes away or fails
        self._ids = itertools.count(1)

    # pairing --------------------------------------------------------------------------------------------------
    def paired(self) -> bool:
        return bool(self.pairings.list())

    def pair(self) -> str:
        return self.pairings.add()

    def unpair(self, id_: str | None = None) -> None:
        self.pairings.remove(id_)
        for name in [id_] if id_ else list(self.clients):
            client = self.clients.pop(name, None)
            if client is None:
                continue
            client.waiter += 1  # a poll still waiting gets nothing
            client.queue.clear()
            client.ready.set()
            for future in client.pending.values():
                if not future.done():
                    future.set_exception(LinkLost("unpaired"))

    # what the extension calls -----------------------------------------------------------------------------------
    def _alive(self, id_: str | None) -> bool:
        client = self.clients.get(id_)
        return client is not None and client.seen is not None and self.clock() - client.seen < ALIVE_S

    def connected(self) -> bool:
        return any(self._alive(id_) for id_ in self.clients)

    def touch(self, id_: str, name: str, version: str | None = None) -> None:
        was = self.connected()
        if self._alive(id_) and name != self.clients[id_].name:
            raise OtherFirefox
        client = self.clients.setdefault(id_, Client())
        client.name, client.seen, client.version = name, self.clock(), version or client.version
        self.pairings.mark(id_, client.version)
        if not was:
            self.on_connect()

    async def next_command(self, id_: str) -> dict | None:
        """The next command, or None after POLL_S. A newer poll replaces an older one whose connection may be dead."""
        client = self.clients[id_]
        client.waiter += 1
        me = client.waiter
        client.ready.set()  # lets the older poll go
        await asyncio.sleep(0)
        deadline = self.clock() + POLL_S
        while me == client.waiter:
            if client.queue:
                return client.queue.pop(0)
            client.ready.clear()
            left = deadline - self.clock()
            if left <= 0:
                break
            try:
                await asyncio.wait_for(client.ready.wait(), left)
            except asyncio.TimeoutError:
                break
        return None

    def result(self, id_: str, command_id, value: dict) -> bool:
        client = self.clients.get(id_)
        future = client.pending.get(command_id) if client else None
        if future is None or future.done():
            return False
        future.set_result(value)
        return True

    # what the engine calls ------------------------------------------------------------------------------------
    def _choose(self, type_: str) -> str:
        """The same Firefox as before while it is there, since it has the persona's cookies. Another one takes over only at
        the start of a page: the rest of a visit needs the tab the first one has open."""
        if self._alive(self.active):
            return self.active
        others = [id_ for id_ in self.clients if self._alive(id_)]
        if not others or (type_ != "goto" and self.active is not None):
            raise LinkLost("Firefox is not connected")
        self.active = others[0]
        return self.active

    def _hand_over(self) -> None:
        self.active = next((id_ for id_ in self.clients if id_ != self.active and self._alive(id_)), self.active)

    async def ask(self, type_: str, **fields) -> dict:
        client = self.clients[self._choose(type_)]
        command = {"id": next(self._ids), "type": type_, **fields}
        future = asyncio.get_running_loop().create_future()
        client.pending[command["id"]] = future
        client.queue.append(command)
        client.ready.set()
        try:
            answer = await asyncio.wait_for(future, COMMAND_S)
        except asyncio.TimeoutError:
            self._hand_over()
            raise LinkLost("Firefox did not answer") from None
        finally:
            client.pending.pop(command["id"], None)
            if command in client.queue:
                client.queue.remove(command)
        if answer.get("error") == "unavailable":  # no window open, containers switched off...
            self._hand_over()
            raise LinkLost(str(answer.get("detail") or "Firefox could not open the decoy tab")[:200])
        return answer

    def status(self) -> dict:
        firefoxes = [{**p, "connected": self._alive(p["id"]), "active": p["id"] == self.active and self._alive(p["id"])}
                     for p in self.pairings.list()]
        return {"paired": bool(firefoxes), "connected": self.connected(), "latest": manifest()["version"], "firefoxes": firefoxes}


class RemotePage:
    url = "about:blank"


class ExtensionBrowser:
    """The same interface as browser.Browser, carried out by the paired Firefox."""

    def __init__(self, link: ExtensionLink, blocklist, load_images: bool = True):
        self.link, self.blocklist, self.load_images = link, blocklist, load_images
        self.accept_cookies = False
        self.accepted = 0  # banners accepted since the action began
        self._persona = ""
        self._page = RemotePage()
        self._open = False

    async def use_persona(self, persona_id: str) -> None:
        self._persona = persona_id

    async def page(self) -> RemotePage:
        return self._page

    async def _ask(self, type_: str, **fields) -> dict:
        answer = await self.link.ask(type_, **fields)
        banners = answer.get("banners")
        self.accepted += banners if isinstance(banners, int) and 0 < banners < 100 else 0
        return answer

    async def _navigate(self, page: RemotePage, type_: str, url: str) -> Load:
        if self.blocklist.is_url_blocked(url):
            return Load(False, url, failure="blocked")
        self._open = True
        r = await self._ask(type_, url=url, persona=self._persona, images=self.load_images,
                            consent=self.accept_cookies)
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
        found = (await self._ask("links")).get("links") or []
        return [{"h": x["h"][:MAX_URL], "t": str(x.get("t") or "")[:MAX_TEXT]} for x in found[:MAX_LINKS]
                if isinstance(x, dict) and isinstance(x.get("h"), str)]

    async def finish(self) -> None:
        """Close the decoy tab after every action: it is the user's own Firefox, so nothing stays open in it."""
        if self._open:
            self._open = False
            self._page = RemotePage()
            try:
                await self._ask("close")
            except LinkLost:
                pass  # the extension also closes a tab left without orders

    async def close(self) -> None:
        await self.finish()
