import asyncio

import pytest
from fastapi.testclient import TestClient

from fauxx_py import gateway_signin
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
