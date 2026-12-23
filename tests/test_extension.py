import asyncio
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from fauxx_py import extension_link, gateway_signin
from fauxx_py.engine import Engine
from fauxx_py.extension_link import ExtensionBrowser, ExtensionLink, LinkLost, OtherFirefox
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

    def __init__(self, link, reply):
        self.link, self.reply, self.seen = link, reply, []

    async def run(self):
        while True:
            self.link.touch(ME, "0.1.0")
            command = await self.link.next_command()
            if command:
                self.seen.append(command)
                answer = self.reply(command)
                if answer is not None:
                    self.link.result(command["id"], answer)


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
    client.post("/api/firefox/pairing", headers=GATEWAY)  # a new code replaces the old one
    assert client.post("/api/extension/next", json=body, headers=auth).status_code == 401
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
    engine.link.touch(ME)
    assert {engine._choose_module().name for _ in range(80)} >= {"search", "ad_pollution"}


def test_link_client_rules(tmp_path):
    now = [0.0]
    connects = []
    link = ExtensionLink(Store(tmp_path / "f.db"), on_connect=lambda: connects.append(1), clock=lambda: now[0])
    link.touch(ME)
    link.touch(ME)
    with pytest.raises(OtherFirefox):
        link.touch("other")
    now[0] = extension_link.ALIVE_S + 1
    assert not link.connected()
    with pytest.raises(LinkLost):
        asyncio.run(link.ask("close"))
    link.touch("other")  # the first one is gone
    assert link.client == "other" and len(connects) == 2


def test_a_newer_poll_replaces_a_dead_one(tmp_path):
    async def go():
        link = ExtensionLink(Store(tmp_path / "f.db"))
        link.touch(ME)
        dead = asyncio.create_task(link.next_command())
        await asyncio.sleep(0.01)
        live = asyncio.create_task(link.next_command())
        await asyncio.sleep(0.01)
        asking = asyncio.create_task(link.ask("close"))
        command = await asyncio.wait_for(live, 1)
        assert await asyncio.wait_for(dead, 1) is None and command["type"] == "close"
        assert link.result(command["id"], {}) and await asking == {}
        assert not link.result(command["id"], {})
    asyncio.run(go())
