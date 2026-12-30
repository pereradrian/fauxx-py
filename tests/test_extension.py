import asyncio
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fauxx_py import extension_link, gateway_signin
from fauxx_py.engine import Engine
from fauxx_py.extension_link import ExtensionBrowser, ExtensionLink, LinkLost, OtherFirefox
from fauxx_py.pairings import Pairings
from fauxx_py.store import Store
from fauxx_py.web import create_app

TOKEN = "t" * 40
GATEWAY = {"X-Gateway-Token": TOKEN}
ME = "client-0001"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_signin, "TOKEN", TOKEN)
    monkeypatch.setattr(extension_link, "POLL_S", 0.05)
    with TestClient(create_app(tmp_path, start_engine=False)) as c:
        yield c


class FakeFirefox:
    """Answers commands as the extension does; `reply(command)` returns the result, or None to stay silent."""

    def __init__(self, link, reply, id_="fox1"):
        self.link, self.reply, self.id, self.seen = link, reply, id_, []

    async def run(self):
        while True:
            self.link.touch(self.id, ME, "0.1.0")
            command = await self.link.next_command(self.id)
            if command:
                self.seen.append(command)
                answer = self.reply(command)
                if answer is not None:
                    self.link.result(self.id, command["id"], answer)


def with_firefox(tmp_path, reply, scenario):
    async def go():
        engine = Engine(Store(tmp_path / "f.db"), tmp_path, seed=1)
        engine.store.set("browser", "firefox")
        fox = FakeFirefox(engine.link, reply)
        task = asyncio.create_task(fox.run())
        await asyncio.sleep(0)
        try:
            return await scenario(engine, fox)
        finally:
            task.cancel()
    return asyncio.run(go())


def test_download_is_an_installable_package(client):
    assert client.get("/api/firefox/extension.xpi").status_code == 403  # the dashboard's own sign-in applies
    r = client.get("/api/firefox/extension.xpi", headers=GATEWAY)
    assert "attachment" in r.headers["content-disposition"] and r.headers["content-disposition"].endswith('.xpi"')
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    m = json.loads(z.read("manifest.json"))
    assert {*m["background"]["scripts"], m["browser_action"]["default_popup"], "popup.js", "icon.svg"} <= names
    keys = [set(json.loads(z.read(f"_locales/{tag}/messages.json"))) for tag in ("en", "es", "fr", "ru")]
    assert all(k == keys[0] for k in keys)


def test_extension_routes_need_the_pairing_key(client):
    body = {"client": ME}
    assert client.post("/api/extension/next", json=body).status_code == 401
    # the gateway token opens the dashboard, never the extension's routes
    assert client.post("/api/extension/next", json=body, headers=GATEWAY).status_code == 401
    key = client.post("/api/firefox/pairing", headers=GATEWAY).json()["key"]
    auth = {"Authorization": f"Bearer {key}"}
    assert client.post("/api/extension/next", json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/api/extension/next", json=body, headers=auth).json() == {"command": None}
    assert client.post("/api/extension/next", json={"client": "another-client"}, headers=auth).status_code == 409
    # and the pairing key opens nothing else
    assert client.get("/api/status", headers=auth).status_code == 403
    s = client.get("/api/status", headers=GATEWAY).json()
    assert s["settings"]["browser"] == "firefox" and s["engine"]["firefox"]["connected"] and key not in json.dumps(s)
    check = lambda url: client.post("/api/extension/check", json=dict(body, url=url), headers=auth).json()["blocked"]  # noqa: E731
    assert check("http://192.168.1.1/") and check("javascript:1") and check("") and not check("https://example.org/")
    client.post("/api/firefox/pairing", headers=GATEWAY)  # a second Firefox does not cut off the first
    assert client.post("/api/extension/next", json=body, headers=auth).status_code == 200
    client.delete("/api/firefox/pairing", headers=GATEWAY)
    s = client.get("/api/status", headers=GATEWAY).json()
    assert s["settings"]["browser"] == "builtin" and not s["engine"]["firefox"]["paired"]


def test_pages_load_through_firefox(tmp_path):
    def reply(c):
        if c["type"] == "goto":
            return {"url": c["url"], "status": 403 if "refuses" in c["url"] else 200, "hosts": ["example.org", 7]}
        return {"links": [{"h": "https://example.org/a", "t": "A"}, {"h": None}, "x"]} if c["type"] == "links" else {}

    async def scenario(engine, fox):
        b = ExtensionBrowser(engine.link, engine.domain_blocklist)
        await b.use_persona("p1")
        page = await b.page()
        ok = await b.goto(page, "https://example.org/")
        assert ok.ok and ok.status == 200 and ok.hosts == ["example.org"] and page.url == "https://example.org/"
        assert await b.links(page) == [{"h": "https://example.org/a", "t": "A"}]
        assert (await b.goto(page, "https://example.org/refuses")).failure == "bot_wall"
        before = len(fox.seen)
        assert (await b.goto(page, "http://10.0.0.1/")).failure == "blocked" and len(fox.seen) == before
        await b.finish()
        await b.finish()
        assert [c["type"] for c in fox.seen] == ["goto", "links", "goto", "close"] and fox.seen[0]["persona"] == "p1"
    with_firefox(tmp_path, reply, scenario)


@pytest.mark.parametrize("answer,failure", [({"error": "dns"}, "dead_host"), ({"error": "timeout"}, "transient"),
                                            ({"error": "blocked"}, "blocked"),
                                            ({"url": "http://127.0.0.1/", "status": 200}, "blocked")])
def test_failures(tmp_path, answer, failure):
    async def scenario(engine, fox):
        b = ExtensionBrowser(engine.link, engine.domain_blocklist)
        assert (await b.goto(await b.page(), "https://example.org/")).failure == failure
    with_firefox(tmp_path, lambda c: answer, scenario)


def test_engine_uses_firefox_and_a_lost_one_costs_no_strike(tmp_path, monkeypatch):
    monkeypatch.setattr(extension_link, "COMMAND_S", 0.05)


    async def scenario(engine, fox):
        engine.topic = "COOKING"
        await engine._act(engine.modules["cookie_saturation"])
        row = engine.store.recent(1)[0]
        assert not row["success"] and "LinkLost" in row["detail"] and row["meta"]["browser"] == "firefox"
        assert engine.store.health() == {}
    with_firefox(tmp_path, lambda c: None, scenario)


def test_browser_modules_wait_for_firefox(tmp_path):
    engine = Engine(Store(tmp_path / "f.db"), tmp_path, seed=1)
    engine.store.set("browser", "firefox")
    assert {engine._choose_module().name for _ in range(40)} == {"dns_noise"}
    engine.link.touch("fox1", ME)
    assert {engine._choose_module().name for _ in range(80)} >= {"search", "ad_pollution"}


def test_link_client_rules(tmp_path):
    now = [0.0]
    connects = []
    link = ExtensionLink(Store(tmp_path / "f.db"), on_connect=lambda: connects.append(1), clock=lambda: now[0])
    link.touch("fox1", ME)
    link.touch("fox1", ME)
    with pytest.raises(OtherFirefox):  # a copied profile: the same key in two Firefoxes
        link.touch("fox1", "other")
    now[0] = extension_link.ALIVE_S + 1
    assert not link.connected()
    with pytest.raises(LinkLost):
        asyncio.run(link.ask("close"))
    link.touch("fox1", "other")  # the first one is gone
    assert link.connected() and len(connects) == 2


def test_a_newer_poll_replaces_a_dead_one(tmp_path):
    async def go():
        link = ExtensionLink(Store(tmp_path / "f.db"))
        link.touch("fox1", ME)
        dead = asyncio.create_task(link.next_command("fox1"))
        await asyncio.sleep(0.01)
        live = asyncio.create_task(link.next_command("fox1"))
        await asyncio.sleep(0.01)
        asking = asyncio.create_task(link.ask("close"))
        command = await asyncio.wait_for(live, 1)
        assert await asyncio.wait_for(dead, 1) is None and command["type"] == "close"
        assert not link.result("fox2", command["id"], {})  # not its command
        assert link.result("fox1", command["id"], {}) and await asking == {}
        assert not link.result("fox1", command["id"], {})
    asyncio.run(go())


def test_two_firefoxes_take_turns_only_when_one_goes_away(tmp_path):
    now = [0.0]

    async def go():
        link = ExtensionLink(Store(tmp_path / "f.db"), clock=lambda: now[0])

        async def visit(type_="goto"):
            asking = asyncio.create_task(link.ask(type_))
            await asyncio.sleep(0)
            for id_, c in link.clients.items():
                if c.queue:
                    command = c.queue.pop(0)
                    link.result(id_, command["id"], {})
                    await asking
                    return id_
            await asking
        link.touch("fox1", "a" * 8)
        link.touch("fox2", "b" * 8)
        assert [await visit(), await visit("links"), await visit()] == ["fox1"] * 3
        now[0] = extension_link.ALIVE_S + 1
        link.touch("fox2", "b" * 8)
        with pytest.raises(LinkLost):  # the open tab was in the first one
            await visit("links")
        assert await visit() == "fox2"
        link.touch("fox1", "a" * 8)
        assert await visit() == "fox2"  # back, but the persona's cookies are now in the second
    asyncio.run(go())


def test_pairings(tmp_path):
    store = Store(tmp_path / "f.db")
    pairings = Pairings(store, "firefoxes")
    pairings.adopt(hashlib.sha256(b"old").hexdigest(), 5.0, "0.1.0")  # the only key of earlier versions
    pairings.adopt(hashlib.sha256(b"older").hexdigest(), 5.0)
    old = pairings.find("Bearer old")
    assert old and pairings.find("Bearer older") is None and pairings.find("old") is None and pairings.find("") is None
    unused, second = pairings.add(), pairings.add()
    assert pairings.find(f"Bearer {unused}") is None  # a code nobody used is replaced by the next
    id_ = pairings.find(f"bearer {second}")
    pairings.mark(id_, "0.2.0")
    third = pairings.add()
    assert [p["version"] for p in pairings.list()] == ["0.1.0", "0.2.0", None] and second not in json.dumps(store.get("firefoxes"))
    pairings.remove(id_)
    assert pairings.find(f"Bearer {second}") is None and pairings.find(f"Bearer {third}") and pairings.find("Bearer old") == old
    pairings.remove()
    assert pairings.list() == []


def test_no_name_on_the_dashboard_looks_like_an_ad():
    """AdNauseam's own box was once called ad-section, and every ad blocker hid it, the fork first."""
    page = (Path(extension_link.__file__).parent / "dashboard.html").read_text(encoding="utf-8")
    names = [n for value in re.findall(r'(?:id|class)="([^"]+)"', page) for n in value.split()]
    assert names and not [n for n in names if re.search(r"(^|[-_])(ads?|advert|banner|sponsor\w*|promo)([-_]|$)", n, re.I)]


def test_cookie_banners_are_accepted_only_if_the_owner_says_so(tmp_path):
    async def scenario(engine, fox):
        browser = ExtensionBrowser(engine.link, engine.domain_blocklist)
        page = await browser.page()
        await browser.goto(page, "https://example.org/")
        assert fox.seen[-1]["consent"] is False
        browser.accept_cookies = True
        await browser.goto(page, "https://example.org/")
        assert fox.seen[-1]["consent"] is True
        await browser.finish()
        assert browser.accepted == 3  # one reported with each answer
    answers = iter([1, 1, 1])
    with_firefox(tmp_path, lambda c: {"url": "https://example.org/", "status": 200, "hosts": [], "banners": next(answers)}, scenario)
    assert Store(tmp_path / "new.db").get("accept_cookies") is False


def test_an_order_lost_on_the_way_is_sent_again_once(tmp_path):
    async def go():
        link = ExtensionLink(Store(tmp_path / "x.db"))
        link.pair()
        id_ = link.pairings.list()[0]["id"]
        link.touch(id_, ME)
        asked = asyncio.create_task(link.ask("goto", url="https://example.org/"))
        await asyncio.sleep(0)
        first = await link.next_command(id_)   # this answer never arrives
        second = await link.next_command(id_)  # it asks for work without having answered
        assert second["id"] == first["id"]
        assert await link.next_command(id_) is None  # not for ever
        assert link.result(id_, first["id"], {"url": "x"}) and (await asked)["url"] == "x"
        asked = asyncio.create_task(link.ask("links"))
        await asyncio.sleep(0)
        third = await link.next_command(id_)
        assert link.result(id_, third["id"], {"links": []}) and not link.clients[id_].sent  # answered: never again
        await asked
        assert await link.next_command(id_) is None and not link.clients[id_].sent
    extension_link.POLL_S, before = 0.05, extension_link.POLL_S
    try:
        asyncio.run(go())
    finally:
        extension_link.POLL_S = before


@pytest.mark.parametrize("answer, said", [
    ({"error": "stuck", "detail": "the page stopped responding"}, "fail (transient: stuck the page stopped responding)"),
    ({"error": "network", "detail": "NS_ERROR_NET_TIMEOUT"}, "fail (transient: NS_ERROR_NET_TIMEOUT)"),
    ({"url": "https://example.org/", "status": 403}, "fail (bot_wall: HTTP 403)"),
    ({"error": "unavailable", "detail": "no window at https://example.org/?q=secret"}, "fail (LinkLost: no window at)"),
])
def test_every_failure_says_why_without_addresses(tmp_path, capsys, answer, said):
    async def scenario(engine, fox):
        engine.store.set("browser", "firefox")
        await engine._act(engine.modules["ad_pollution"])
    with_firefox(tmp_path, lambda c: answer if c["type"] == "goto" else {}, scenario)
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("STAT"))
    assert line.endswith(said) and "secret" not in line and "://" not in line
