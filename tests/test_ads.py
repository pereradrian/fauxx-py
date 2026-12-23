"""The ads reported by the AdNauseam fork: its key, what is stored, how ads are classified and counted."""
import sqlite3
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from fauxx_py import ads
from fauxx_py.store import Store
from fauxx_py.web import create_app

NOW = time.time()


def ad(n=0, **changes):
    return {"id": f"{n:024x}", "found": NOW * 1000, "kind": "img", "host": "www.tienda.example", "via": "ad.doubleclick.net",
            "path": "/", "title": "Vuelos baratos a Roma desde Madrid", "text": "", "site": "a" * 12, "clicked": False} | changes


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, start_engine=False)


@pytest.fixture
def client(app):
    return TestClient(app, client=("127.0.0.1", 1), base_url="http://127.0.0.1")


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def test_each_extension_has_its_own_key(client, app):
    ads_key, decoy_key = client.post("/api/ads/pairing").json()["key"], app.state.engine.link.pair()
    report = lambda key: client.post("/api/extension/ads", json={"ads": []}, headers=auth(key)).status_code
    check = lambda key: client.post("/api/extension/check", json={"client": "c" * 10}, headers=auth(key)).status_code
    assert report(ads_key) == 200 and report(decoy_key) == 401 and report("") == 401
    assert check(ads_key) == 401 and check(decoy_key) != 401
    client.delete("/api/ads/pairing")
    assert report(ads_key) == 401 and app.state.engine.link.pairings.find(f"Bearer {decoy_key}")


def test_reported_ads_are_stored_once_and_cleared(client, app):
    key = client.post("/api/ads/pairing").json()["key"]
    send = lambda *batch: client.post("/api/extension/ads", json={"ads": list(batch)}, headers=auth(key))
    assert send(ad(1), ad(2, title="Pienso"), {"id": "x"}, "junk", ad(3, host="<b>")).json() == {"stored": 2}
    send(ad(1, clicked=True))
    rows = {r["id"][-1]: r for r in client.get("/api/ads").json()}
    assert len(rows) == 2 and rows["1"]["clicked"] and not rows["2"]["clicked"]
    assert send(*[ad(n) for n in range(ads.MAX_BATCH + 1)]).status_code == 400
    assert client.post("/api/extension/ads", json=[], headers=auth(key)).status_code == 400
    app.state.engine.store.clear_all_data()
    assert client.get("/api/ads").json() == []


@pytest.mark.parametrize("changes, advertiser, network", [
    ({}, "tienda.example", "Google"),
    ({"host": "ad.doubleclick.net"}, None, "Google"),
    ({"host": "shop.example", "via": "shop.example"}, "shop.example", None),
    ({"host": "store.google.com"}, "store.google.com", "Google"),
])
def test_advertiser_and_network(changes, advertiser, network):
    got = ads.clean(ad(**changes), NOW)
    assert (got["advertiser"], got["network"]) == (advertiser, network)


@pytest.mark.parametrize("text, category", [
    ("Vuelos baratos a Roma desde Madrid", "TRAVEL"), ("Pienso para perros adultos -20%", "PETS"),
    ("Pisos en venta en Valencia", "REAL_ESTATE"), ("Descubre más", None), ("", None),
])
def test_classify_spanish_and_unsure(text, category):
    assert ads.classify("unknown.example", text) == category


def test_statistics(app):
    store = app.state.engine.store
    batch = [ad(n, site=f"{n:012x}") for n in range(3)] + [ad(9, title="", host="other.example"), ad(8, found=(NOW - 60 * 86400) * 1000)]
    store.add_ads([ads.clean(a, NOW) for a in batch])
    got = ads.stats(store, 30)
    assert (got["total"], got["advertisers"], got["retargeted"], got["classified"]) == (4, 2, 1, 3)
    assert got["ads"] == {"TRAVEL": 1.0} and not got["enough"] and got["top"][0]["sites"] == 3
    assert ads.stats(store, 90)["total"] == 5


def test_comparison_lists_each_advertiser_once(app):
    store = app.state.engine.store
    mine = [ad(n, site=f"{n:012x}", title=f"Vuelo {n}") for n in range(2)]
    theirs = [ad(20 + n, host="other.example", decoy=True, title=f"Pienso {n}") for n in range(2)] + [ad(30, decoy=True)]
    store.add_ads([ads.clean(a, NOW) for a in mine + theirs])
    got = ads.compare(store, 30, NOW + 1)
    assert (got["user"]["total"], got["decoys"]["total"]) == (2, 3)
    assert [(a["user"], a["decoys"], a["user_sites"]) for a in got["advertisers"]] == [(2, 1, 2), (0, 2, 0)]


def test_download_only_when_the_file_is_there(client, tmp_path):
    assert client.get("/api/ads/extension.xpi").status_code == 404 and client.get("/api/status").json()["fork"]["latest"] is None
    with zipfile.ZipFile(tmp_path / "adnauseam-fauxx.xpi", "w") as package:
        package.writestr("manifest.json", '{"version": "3.29.6.1"}')
    assert client.get("/api/ads/extension.xpi").status_code == 200
    assert client.get("/api/status").json()["fork"]["latest"] == "3.29.6.1"


def test_installed_forks_are_noticed(client, app):
    fork = lambda: client.get("/api/status").json()["fork"]
    flags = lambda: [fork()[k] for k in ("paired", "installed", "connected")]
    pair = lambda: auth(client.post("/api/ads/pairing").json()["key"])
    call = lambda key, **body: client.post("/api/extension/ads", json={"ads": []} | body, headers=key).status_code
    first = pair()
    assert flags() == [True, False, False]
    call(first, version="3.29.6.1")
    assert flags() == [True, True, True] and fork()["firefoxes"][0]["version"] == "3.29.6.1"
    second = pair()  # another Firefox: the first one goes on
    assert call(first, version="<b>") == call(second, version="3.29.6.4") == 200
    assert [f["version"] for f in fork()["firefoxes"]] == [None, "3.29.6.4"]
    client.delete(f"/api/ads/pairing?id={fork()['firefoxes'][0]['id']}")
    assert call(first) == 401 and call(second) == 200
    store = app.state.engine.store
    store.set("ad_forks", [f | {"seen": time.time() - ads.QUIET - 1} for f in store.get("ad_forks")])
    assert flags() == [True, True, False]
    client.delete("/api/ads/pairing")
    assert flags() == [False, False, False]


def test_decoy_ads_are_a_series_of_their_own(client, app):
    engine = app.state.engine
    engine.store.activate_persona({"id": "p1", "interests": ["TRAVEL"], "created_at": NOW})
    engine.visits.append([NOW - 5, NOW + 5, "COOKING", "p1"])
    key = auth(client.post("/api/ads/pairing").json()["key"])
    pets = {"title": "Pienso para perros adultos -20%"}
    client.post("/api/extension/ads", headers=key, json={"ads": [ad(1), ad(2, **pets), ad(3, decoy=True), ad(4, decoy=True, **pets),
                                                                 ad(5, decoy=True, found=(NOW - 900) * 1000)]})
    mine, decoys = (client.get(f"/api/ads/stats?series={s}").json() for s in ("user", "decoys"))
    assert (mine["total"], decoys["total"], mine["fit"]) == (2, 3, None)
    # the one seen outside any known visit has no page topic, so it says nothing about the persona
    assert decoys["fit"] == {"elsewhere": 2, "matched": 1, "own_share": 0.5, "enough": False}
    rows = {r["id"][-1]: r["page_topic"] for r in client.get("/api/ads?series=decoys").json()}
    assert rows == {"3": "COOKING", "4": "COOKING", "5": None}


def test_the_first_ads_table_is_upgraded(tmp_path):
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("CREATE TABLE ads (id TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT, advertiser TEXT, network TEXT, title TEXT, "
                "text TEXT, path TEXT, site TEXT, clicked INTEGER NOT NULL, category TEXT)")
    old.execute("INSERT INTO ads(id,at,clicked) VALUES('x',1,0)")
    old.commit()
    old.close()
    for _ in range(2):
        assert [r["series"] for r in Store(tmp_path / "old.db").ads()] == ["user"]


def test_the_same_ad_under_another_id_is_not_counted_twice(client, app, tmp_path):
    key = auth(client.post("/api/ads/pairing").json()["key"])
    send = lambda *batch: client.post("/api/extension/ads", json={"ads": list(batch)}, headers=key)
    send(ad(1), ad(2, title="Pienso para perros"), ad(3, decoy=True), ad(4, decoy=True))
    send(ad(5, site="b" * 12), ad(6, title="Pienso para perros"))  # a new installation with the same collection
    store = app.state.engine.store
    assert {r["id"][-1] for r in store.ads()} == {"5", "6"} and len(store.ads(series="decoys")) == 2
    store.db.execute("INSERT INTO ads SELECT 'copy',at,kind,advertiser,network,title,text,path,site,clicked,category,series,page_topic,"
                     "persona FROM ads WHERE id LIKE '%5'")
    assert len(store.ads()) == 3 and len(Store(store.path if hasattr(store, "path") else tmp_path / "fauxx.db").ads()) == 2
