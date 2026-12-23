import asyncio
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fauxx_py import gateway_signin, web
from fauxx_py.engine import Engine
from fauxx_py.modules.dns_noise import DnsNoiseModule
from fauxx_py.store import Store
from fauxx_py.web import create_app

TOKEN = "t" * 40


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_signin, "TOKEN", TOKEN)
    app = create_app(tmp_path, start_engine=False)
    with TestClient(app) as c:
        yield c


def test_refuses_without_gateway_token(client):
    assert client.get("/health").status_code == 200  # liveness control stays open
    assert client.get("/").status_code == 403
    assert client.get("/api/status").status_code == 403


def test_dashboard_and_api(client):
    h = {"X-Gateway-Token": TOKEN}
    assert client.get("/health", headers=h).json()["ok"]
    assert "fauxx-py" in client.get("/", headers=h).text
    s = client.get("/api/status", headers=h).json()
    assert s["settings"]["intensity"] == "medium" and abs(sum(s["weights"].values()) - 1) < 1e-6
    r = client.post("/api/settings", headers=h, json={"intensity": "low", "modules": {"dns_noise": False}, "locale": "es"})
    assert r.json()["intensity"] == "low" and r.json()["modules"]["dns_noise"] is False
    assert client.post("/api/settings", headers=h, json={"intensity": "insane"}).status_code == 400
    assert client.post("/api/profile", headers=h, json={"age_range": "AGE_25_34", "interests": ["GAMING"]}).status_code == 200
    assert client.post("/api/import/text", headers=h, json={"text": "Golf\nVideo Games"}).json()["categories"]
    assert client.post("/api/import/text", headers=h, json={"text": "zzzz"}).status_code == 400
    p = client.post("/api/persona/rotate", headers=h).json()
    assert len(p["interests"]) == 3
    assert client.get("/api/actions", headers=h).json()[0]["type"] == "PERSONA_ROTATE"


def test_engine_dns_action_logged(tmp_path):
    store = Store(tmp_path / "f.db")

    async def go():
        engine = Engine(store, tmp_path, seed=1)
        calls = []

        async def fake(host):
            calls.append(host)
            return 1
        module = DnsNoiseModule(engine, resolver=fake)
        engine.topic = "COOKING"
        await engine._act(module)
        return calls

    calls = asyncio.run(go())
    assert len(calls) >= 4
    row = store.recent(1)[0]
    assert row["type"] == "DNS_LOOKUP" and row["success"] and row["meta"]["lookups"] == len(calls)


def test_settings_validation_and_new_pages(client):
    h = {"X-Gateway-Token": TOKEN}
    ok = lambda r: r.status_code == 200  # noqa: E731
    assert ok(client.post("/api/settings", headers=h, json={"theme": "dark", "ui_language": "fr", "log_retention_days": 14,
                                                            "load_images": False, "adversarial": True}))
    for bad in ({"theme": "pink"}, {"ui_language": "xx"}, {"log_retention_days": 5},
                {"engines": {"google": False, "bing": False, "duckduckgo": False, "yahoo": False}},
                {"dns": {"mode": "plain", "plain_server": "not an ip"}},
                {"dns": {"mode": "doh", "doh_provider": "custom", "doh_url": "http://dns.example.net/q"}},
                {"dns": {"mode": "dot"}}):
        assert client.post("/api/settings", headers=h, json=bad).status_code == 400, bad
    assert ok(client.post("/api/settings", headers=h, json={"dns": {"mode": "doh", "doh_provider": "cloudflare",
                                                                    "route_noise": True}}))
    assert client.get("/api/status", headers=h).json()["settings"]["dns"]["doh_provider"] == "cloudflare"


def test_custom_pool_profile_and_log_api(client):
    h = {"X-Gateway-Token": TOKEN}
    r = client.post("/api/custom-pool/sites", headers=h, json={"text": "example.org\nhttp://192.168.1.1\nexample.org"}).json()
    assert r["pool"]["sites"] == ["https://example.org/"] and [x.get("reason") for x in r["results"]] == [None, "local_host", "duplicate"]
    r = client.post("/api/custom-pool/searches", headers=h, json={"text": "recetas de lentejas\ncall 988 now"}).json()
    assert r["pool"]["searches"] == ["recetas de lentejas"] and r["results"][1]["reason"] == "blocked"
    assert client.delete("/api/custom-pool/searches?value=recetas%20de%20lentejas", headers=h).json()["searches"] == []
    assert client.post("/api/custom-pool/other", headers=h, json={"text": "x"}).status_code == 404
    p = client.post("/api/profile", headers=h, json={"age_range": "AGE_25_34", "custom_interests": ["gaming", "zxqvj"]})
    assert p.status_code == 200 and p.json()["custom_interests"] == ["gaming", "zxqvj"]
    assert client.post("/api/profile", headers=h, json={"custom_interests": ["call 988 now"]}).status_code == 400
    m = client.post("/api/interests/preview", headers=h, json={"interests": ["gaming", "zxqvj"]}).json()
    assert m[0]["category"] == "GAMING" and m[1]["category"] is None
    client.post("/api/persona/rotate", headers=h)
    rows = client.get("/api/actions?type=PERSONA_ROTATE&ok=1", headers=h).json()
    assert rows and client.get("/api/actions?type=SEARCH_QUERY", headers=h).json() == []
    assert "words]" not in client.get("/api/log/export", headers=h).text
    gh = client.get("/api/log/export?target=github", headers=h).json()
    assert gh["url"].startswith("https://github.com/pereradrian/fauxx-py/issues/new") and gh["embedded"]
    assert client.post("/api/import/text", headers=h, json={"text": "Golf", "control": True}).json()["control"] is True
    assert client.get("/api/status", headers=h).json()["engine"]["control"]["state"] == "COLLECTING"
    assert client.get("/api/labels", headers=h).json()["es"]["category_cooking"]
    client.post("/api/settings", headers=h, json={"theme": "dark"})
    assert client.delete("/api/data", headers=h).status_code == 200
    s = client.get("/api/status", headers=h).json()
    assert s["settings"]["profile"] is None and s["imported"] == {} and client.get("/api/actions", headers=h).json() == []
    assert s["settings"]["theme"] == "dark"  # preferences survive


def test_action_timeout_resets_the_browser(tmp_path, monkeypatch):
    from fauxx_py import engine as engine_module
    monkeypatch.setattr(engine_module, "ACTION_TIMEOUT_S", 0.05)
    closed = []

    class Stuck:
        name, action_type = "dns_noise", "DNS_LOOKUP"

        async def run(self, category, rng):
            await asyncio.sleep(5)

    class FakeBrowser:
        async def close(self):
            closed.append(True)

    async def go():
        e = Engine(Store(tmp_path / "f.db"), tmp_path, seed=1)
        e.topic, e.browser = "COOKING", FakeBrowser()
        await e._act(Stuck())
        return e

    e = asyncio.run(go())
    assert closed and e.browser is None and "timed out" in e.store.recent(1)[0]["detail"]


def test_abandoned_browser_futures_are_not_errors():
    from fauxx_py.engine import loop_error_handler
    forwarded = []

    class Loop:
        def default_exception_handler(self, context):
            forwarded.append(context)

    playwright_error = type("TimeoutError", (Exception,), {"__module__": "playwright._impl._errors"})
    loop_error_handler(Loop(), {"message": "Future exception was never retrieved", "exception": playwright_error()})
    assert forwarded == []
    loop_error_handler(Loop(), {"message": "other", "exception": ValueError("x")})
    assert len(forwarded) == 1


def test_every_dashboard_text_exists_in_every_language():
    page = (Path(web.__file__).parent / "dashboard.html").read_text(encoding="utf-8")
    keys = set(re.findall(r'data-(?:t|i)="(\w+)"', page))
    assert len(keys) > 50 and not [k for k in keys if len(re.findall(r'(?<=[{,\n])' + k + ':"', page)) != 4]
