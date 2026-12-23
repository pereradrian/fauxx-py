"""The built-in browser's own upkeep, with fake Playwright objects (CI has no browser)."""
import asyncio

import pytest

from fauxx_py.blocklist import DomainBlocklist
from fauxx_py.browser import Browser, BrowserDied
from fauxx_py.engine import Engine
from fauxx_py.store import Store


class FakePage:
    url = "about:blank"

    def __init__(self, error=None):
        self.error, self.closed, self.handlers = error, False, {}

    def on(self, event, handler):
        self.handlers[event] = handler

    async def goto(self, url, wait_until=None):
        raise RuntimeError(self.error)

    async def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, *pages):
        self.pages = list(pages)

    async def close(self):
        pass


def browser(tmp_path, *pages):
    b = Browser(tmp_path, DomainBlocklist(), "es", "ES")
    b._ctx, b._persona = FakeContext(*pages), "p"
    for page in pages:
        b._watch(page)
    return b


def test_windows_opened_by_pages_are_closed_after_the_action(tmp_path):
    main, popup, other = FakePage(), FakePage(), FakePage()
    asyncio.run(browser(tmp_path, main, popup, other).finish())
    assert not main.closed and popup.closed and other.closed


@pytest.mark.parametrize("error", ["Page.goto: Page crashed", "Page.goto: Target page, context or browser has been closed"])
def test_a_dead_page_is_not_a_failure_of_the_site(tmp_path, error):
    b = browser(tmp_path, FakePage(error))
    with pytest.raises(BrowserDied):
        asyncio.run(b.goto(b._ctx.pages[0], "https://example.org/"))
    b = browser(tmp_path, FakePage("Page.goto: net::ERR_CONNECTION_RESET"))
    assert asyncio.run(b.goto(b._ctx.pages[0], "https://example.org/")).failure == "transient"


def test_a_crash_between_actions_is_noticed(tmp_path):
    page = FakePage("Page.goto: net::ERR_ABORTED")
    b = browser(tmp_path, page)
    page.handlers["crash"](page)
    with pytest.raises(BrowserDied):
        asyncio.run(b.goto(page, "https://example.org/"))


def test_the_engine_restarts_a_dead_browser_without_holding_the_site_back(tmp_path):
    async def go():
        e = Engine(Store(tmp_path / "f.db"), tmp_path, seed=1)
        e.topic, e.browser = "COOKING", browser(tmp_path, FakePage("Page.goto: Page crashed"))
        e.browser._persona = e.persona_key("SITES").replace(":", "-")
        await e._act(e.modules["cookie_saturation"])
        return e
    e = asyncio.run(go())
    assert e.browser is None and e.store.health() == {} and "BrowserDied" in e.store.recent(1)[0]["detail"]
