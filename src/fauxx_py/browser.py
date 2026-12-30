"""The decoy browser: one real headless Chromium (Playwright) with a cookie jar per persona.

Unlike Fauxx's Android WebView, this port presents ONE honest identity: Playwright's own Chromium, its own
User-Agent and no fingerprint, device or visibility tricks. Sites that refuse automated visitors are left alone
(see health.py) rather than worked around. Every main-frame navigation is re-checked against the domain blocklist,
downloads are refused, and the hosts each page requests are remembered (in memory) for DNS noise.
"""
from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

NAV_TIMEOUT_MS = 30_000
EVAL_TIMEOUT_S = 5.0

COLLECT_LINKS_JS = """() => { const a = []; for (const l of document.links) { if (a.length >= 60) break;
  const h = l.href; if (h && h.startsWith('http')) a.push({h, t: (l.innerText || l.getAttribute('aria-label') || l.title || '')
  .replace(/\\s+/g, ' ').trim().substring(0, 200)}); } return a; }"""
CLICK_JS = """(href) => { for (const l of document.links) { if (l.href === href) { l.click(); return 'clicked'; } }
  return 'missing'; }"""


@dataclass
class Load:
    ok: bool
    url: str = ""
    status: int | None = None
    failure: str | None = None  # dead_url | dead_host | bot_wall | transient | blocked
    hosts: list[str] = field(default_factory=list)
    detail: str = ""  # what exactly went wrong, for the log


def short(text) -> str:
    """An error message fit for the log: no addresses (they carry searches), one short line."""
    code = re.search(r"\b(?:NS_)?(?:ERR|ERROR)_\w+", str(text))
    return code.group() if code else " ".join(re.sub(r"\S*://\S*", "", str(text)).split())[:80]


def classify(status: int | None, error: str | None) -> str | None:
    if error:
        if "ERR_NAME_NOT_RESOLVED" in error:
            return "dead_host"
        if "ERR_BLOCKED" in error or "ERR_ABORTED" in error:
            return "blocked"
        return "transient"
    if status is None:
        return None
    if status in (404, 410):
        return "dead_url"
    if status in (401, 403, 429):
        return "bot_wall"
    if status >= 500:
        return "transient"
    return None


class BrowserDied(Exception):
    """The page or the whole browser is gone (typically killed for memory): not the site's fault, so no strike for it."""


class Browser:
    def __init__(self, data_dir: Path, blocklist, locale_tag: str, region: str, headless: bool = True,
                 load_images: bool = False, proxy_port: int | None = None):
        self.data_dir = Path(data_dir) / "profiles"
        self.blocklist, self.locale = blocklist, f"{locale_tag}-{region}"
        self.headless, self.load_images, self.proxy_port = headless, load_images, proxy_port
        self._pw = None
        self._ctx = None
        self._persona = None
        self._hosts: list[str] = []
        self._dead = False

    async def use_persona(self, persona_id: str) -> None:
        """Switch to the persona's own cookie jar, site storage and cache; older personas' jars are deleted."""
        if self._persona == persona_id and self._ctx and not self._dead:
            return
        await self.close()
        from playwright.async_api import async_playwright
        self._pw = await async_playwright().start()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for old in self.data_dir.iterdir():
            if old.name != persona_id:
                shutil.rmtree(old, ignore_errors=True)
        options = {"proxy": {"server": f"http://127.0.0.1:{self.proxy_port}"}} if self.proxy_port else {}
        self._ctx = await self._pw.chromium.launch_persistent_context(
            str(self.data_dir / persona_id), headless=self.headless, locale=self.locale, accept_downloads=False,
            args=["--disable-dev-shm-usage"], **options)
        self._ctx.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        await self._ctx.route("**/*", self._gate)
        self._ctx.on("request", lambda r: self._hosts.append(urlsplit(r.url).hostname or ""))
        self._dead = False
        for page in self._ctx.pages:
            self._watch(page)
        self._ctx.on("page", self._watch)
        self._ctx.on("close", self._died)
        self._persona = persona_id

    def _watch(self, page) -> None:
        page.on("crash", self._died)

    def _died(self, _source) -> None:
        self._dead = True

    def _failed(self, url: str, error: Exception) -> Load:
        """A crashed page answers every later navigation with an error, so it must be replaced, never retried."""
        text = str(error) or "error"
        if self._dead or "crashed" in text or "has been closed" in text:
            self._dead = True
            raise BrowserDied(text.splitlines()[0][:200]) from None
        return Load(False, url, None, classify(None, text), self.take_hosts(), short(text))

    async def _gate(self, route):
        req = route.request
        if req.is_navigation_request() and self.blocklist.is_url_blocked(req.url):
            await route.abort("blockedbyclient")
        elif not self.load_images and req.resource_type == "image":
            await route.abort("blockedbyclient")  # images skipped: saves data, but pixel trackers never record the visit
        else:
            await route.continue_()

    async def page(self):
        pages = self._ctx.pages
        return pages[0] if pages else await self._ctx.new_page()

    async def goto(self, page, url: str) -> Load:
        if self.blocklist.is_url_blocked(url):
            return Load(False, url, failure="blocked")
        self._hosts = []
        try:
            resp = await page.goto(url, wait_until="domcontentloaded")
            status = resp.status if resp else None
            return Load(classify(status, None) is None, page.url, status, classify(status, None), self.take_hosts(), f"HTTP {status}")
        except Exception as e:  # noqa: BLE001 - Playwright raises one Error type for every network failure
            return self._failed(url, e)

    def take_hosts(self) -> list[str]:
        hosts, self._hosts = self._hosts, []
        return hosts

    async def links(self, page) -> list[dict]:
        try:
            return await asyncio.wait_for(page.evaluate(COLLECT_LINKS_JS), EVAL_TIMEOUT_S) or []
        except Exception:  # noqa: BLE001
            return []

    async def click(self, page, href: str) -> Load:
        """Click the page's own anchor (its click instrumentation and referrer behave as for a person)."""
        if self.blocklist.is_url_blocked(href):
            return Load(False, href, failure="blocked")
        self._hosts = []
        try:
            async with page.expect_navigation(wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS) as nav:
                if await page.evaluate(CLICK_JS, href) != "clicked":
                    return Load(False, href, failure="transient", detail="the link is gone")
            resp = await nav.value
            status = resp.status if resp else None
            return Load(classify(status, None) is None, page.url, status, classify(status, None), self.take_hosts(), f"HTTP {status}")
        except Exception as e:  # noqa: BLE001
            return self._failed(href, e)

    async def finish(self) -> None:
        """After an action: close the windows its pages opened (each keeps a process and its memory). Ours stays."""
        for extra in self._ctx.pages[1:] if self._ctx else []:
            try:
                await extra.close()
            except Exception:  # noqa: BLE001 - it closed or crashed on its own
                pass

    async def close(self) -> None:
        if self._ctx:
            try:
                await self._ctx.close()
            except Exception:  # noqa: BLE001
                pass
        if self._pw:
            await self._pw.stop()
        self._ctx = self._pw = self._persona = None
