import asyncio
import random
import socket
import struct
import threading
import time

import pytest

from fauxx_py import adversarial, custompool, dns, logexport, personas, targeting, trackers
from fauxx_py.blocklist import DomainBlocklist, QueryBlocklist
from fauxx_py.crawl import CrawlList
from fauxx_py.health import Health
from fauxx_py.mapper import map_category, map_interest
from fauxx_py.queries import CATEGORIES
from fauxx_py.sensitive import SensitivePurchases, matches_attribute
from fauxx_py.store import IMPORT_MAX_AGE_DAYS, Store


# ---- custom interests -----------------------------------------------------------------------------------------
def test_mapper():
    assert map_category("Video Games") == "GAMING"
    assert map_category("woodworking") is None or map_category("woodworking") in CATEGORIES
    assert map_interest("gaming").confidence == "HIGH" and map_interest("gaming").category == "GAMING"
    assert map_interest("zxqvj").confidence == "NONE"
    assert map_category("climate change") == "ENVIRONMENT"


def test_custom_interest_suppresses_and_unmapped_damps():
    base = targeting.layer1({"interests": []})
    w = targeting.layer1({"custom_interests": ["gaming"]})
    assert w["GAMING"] == targeting.L1_CLOSE and base["GAMING"] == 1.0
    damped = targeting.layer1({"custom_interests": ["zxqvj"]})
    assert all(v == pytest.approx(0.92) for v in damped.values())


# ---- sensitive purchases and attributes ------------------------------------------------------------------------
def test_sensitive_words_in_four_languages_and_stems():
    sp = SensitivePurchases()
    assert sp.mentions("https://www.zara.com/es/en/baby-girl-l1234.html")
    assert sp.mentions_text("Farmacia online") and sp.mentions_text("grossesse") and sp.mentions_text("Аптека")
    assert sp.mentions_text("best breast pump") is True or sp.mentions_text("breast-pump") is True
    assert not sp.mentions("https://www.zara.com/es/en/man-jackets-l640.html")
    assert sp.is_shop("www.zara.com") and sp.is_shop("shop.sephora.es") and not sp.is_shop("wikipedia.org")
    assert "PARENTING" in sp.no_shop_click and "COOKING" not in sp.no_shop_click


def test_crawl_sensitive_shop_page(tmp_path):
    store = Store(tmp_path / "f.db")
    crawl = CrawlList("en", DomainBlocklist(), Health(store))
    assert crawl.is_sensitive_shop_page("https://www.zara.com/es/en/baby-l1.html")
    assert crawl.is_sensitive_shop_page("https://www.zara.com/x/", "Pharmacy")
    assert not crawl.is_sensitive_shop_page("https://www.webmd.com/baby/")  # not a shop
    assert not crawl.is_sensitive_shop_page("https://www.zara.com/es/en/man-l1.html")


def test_sensitive_attributes():
    assert matches_attribute("religion") and matches_attribute("sexual orientation")
    assert not matches_attribute("MOTORSPORT RACING") and not matches_attribute("CRAFTS")


# ---- adversarial allocation and drift ------------------------------------------------------------------------
def test_allocator_lowers_inference_within_kl_budget():
    table = adversarial.Cooccurrence()
    assert table.neighbors
    raw = {c: 1.0 for c in CATEGORIES}
    for c in table.neighbors["GAMING"]:  # the user's interest and its neighbours: the surrogate is not saturated
        raw[c] = 0.02
    raw["GAMING"] = 0.5
    combined = adversarial.normalize(raw)
    out = adversarial.allocate(combined, {"GAMING"}, table=table)
    assert abs(sum(out.values()) - 1) < 1e-2 and min(out.values()) >= adversarial.MIN_WEIGHT - 1e-12
    assert adversarial.kl_weights(out, combined) <= adversarial.DEFAULT_KL_BUDGET + 1e-9
    assert adversarial.infer(out, table)["GAMING"] < adversarial.infer(combined, table)["GAMING"] - 0.3
    assert adversarial.allocate(combined, set(), table=table) is combined  # nothing to hide: unchanged


def test_allocator_is_a_no_op_where_the_surrogate_saturates():
    """Upstream's designed surrogate scores nearly every category 1.0 on a near-uniform mix, so there is nothing
    to lower there: the allocator must then leave the weights alone rather than make them worse."""
    table = adversarial.Cooccurrence()
    combined = adversarial.normalize({c: 1.0 for c in CATEGORIES})
    out = adversarial.allocate(combined, {"GAMING", "TECHNOLOGY"}, table=table)
    assert adversarial.kl_weights(out, combined) <= adversarial.DEFAULT_KL_BUDGET + 1e-9
    prot = ("GAMING", "TECHNOLOGY")
    assert sum(adversarial.infer(out, table)[c] for c in prot) <= sum(adversarial.infer(combined, table)[c] for c in prot) + 1e-9


def test_weights_adversarial_stage_is_optional():
    profile = {"interests": ["GAMING", "TECHNOLOGY"]}
    off = targeting.weights(profile, None, None, {"ad_import": False, "personas": False})
    on = targeting.weights(profile, None, None, {"ad_import": False, "personas": False}, adversarial_on=True)
    assert off != on and abs(sum(on.values()) - 1) < 1e-2


def test_drift_and_control():
    s = lambda p, series, at, cats: {"platform": p, "series": series, "at": at, "categories": cats}  # noqa: E731
    assert adversarial.drift([])["state"] == "NOT_IMPORTED"
    assert adversarial.drift([s("google", "POISONED", 1, [])])["state"] == "NO_PROFILE"
    assert adversarial.drift([s("google", "POISONED", 1, ["GAMING"])])["state"] == "COLLECTING"
    d = adversarial.drift([s("google", "POISONED", 1, ["GAMING"]), s("google", "POISONED", 2, ["PETS", "FOOD"])])
    assert d["state"] == "AVAILABLE" and d["kl"] > 0
    assert adversarial.control_divergence([s("google", "POISONED", 1, ["PETS"])])["state"] == "COLLECTING"
    c = adversarial.control_divergence([s("google", "POISONED", 2, ["PETS"]), s("google", "CONTROL", 1, ["GAMING"])])
    assert c["state"] == "AVAILABLE" and c["kl"] > 0
    snaps = [s("google", "POISONED", 1, ["GAMING", "PETS"]), s("google", "POISONED", 2, ["GAMING", "FOOD"])]
    assert adversarial.sticky_confirmed(snaps) == {"GAMING"}
    w = targeting.layer2({"google": ["GAMING", "FOOD"]}, {"GAMING"})
    assert w["GAMING"] == targeting.L2_STICKY and w["FOOD"] == targeting.L2_CONFIRMED and w["PETS"] == targeting.L2_ABSENT


def test_store_snapshots_expire_and_control_is_kept_apart(tmp_path):
    store = Store(tmp_path / "f.db")
    now = time.time()
    store.add_snapshot("google", "POISONED", ["GAMING"], at=now - (IMPORT_MAX_AGE_DAYS + 1) * 86400)
    assert store.imported(now) == {}
    store.add_snapshot("google", "POISONED", ["PETS"], at=now - 86400)
    store.add_snapshot("google", "CONTROL", ["FOOD"], at=now)
    assert store.imported(now) == {"google": ["PETS"]}


# ---- persona realism ------------------------------------------------------------------------------------------------
def test_persona_channels_adopt_in_stages():
    day = 86400
    old = {"id": "old", "created_at": 0, "expires_at": 60 * day, "interests": ["PETS"]}
    new = {"id": "new", "created_at": 100 * day, "expires_at": 160 * day, "interests": ["FOOD"], "immediate": False}
    lags = {c: personas.adoption_lag(new, c) for c in personas.CHANNELS}
    assert len(set(lags.values())) > 1 and all(0 <= v < 0.2 * 60 * day for v in lags.values())
    soon = new["created_at"] + 1
    assert any(personas.persona_for_channel(new, old, c, soon) is old for c in personas.CHANNELS)
    late = new["created_at"] + 20 * day
    assert all(personas.persona_for_channel(new, old, c, late) is new for c in personas.CHANNELS)
    assert personas.persona_for_channel(dict(new, immediate=True), old, "SEARCH", soon)["id"] == "new"
    assert personas.persona_for_channel(None, old, "SEARCH") is None


def test_persona_consistency_and_overlap():
    assert not personas.is_consistent("AGE_65_PLUS", ["ACADEMIC", "PETS"])
    assert not personas.is_consistent("AGE_18_24", ["RETIREMENT", "PETS", "FOOD"])
    assert personas.is_consistent("AGE_35_44", ["PARENTING", "FOOD", "PETS"])
    assert personas.overlap(["A", "B"], ["B", "C"]) == pytest.approx(1 / 3)
    w = targeting.weights(None, None, None, {})
    for seed in range(15):
        p = personas.generate("en", random.Random(seed), w, None, recent_interests=[["PETS", "FOOD", "TRAVEL"]])
        assert personas.is_consistent(p.age_range, p.interests)


# ---- custom pool ----------------------------------------------------------------------------------------------------
def test_custom_pool_rules():
    qb, db = QueryBlocklist().is_blocked_any_locale, DomainBlocklist().is_url_blocked
    assert custompool.validate_query("  noticias   de   mi ciudad ", qb) == "noticias de mi ciudad"
    for bad, why in (("", "blank"), ("call 988 now", "blocked"), ("a" * 300, "too_long"), ("tab\there", "control")):
        with pytest.raises(custompool.Rejected) as e:
            custompool.validate_query(bad, qb)
        assert e.value.reason == why
    assert custompool.validate_url("Example.COM/path#frag", db) == "https://example.com/path"
    for bad, why in (("http://192.168.1.1/", "local_host"), ("localhost", "local_host"), ("https://u:p@example.com", "credentials"),
                     ("ftp://example.com", "not_a_url"), ("router.lan", "local_host"), ("intranet", "local_host"),
                     ("https://www.988lifeline.org/", "blocked")):
        with pytest.raises(custompool.Rejected) as e:
            custompool.validate_url(bad, db)
        assert e.value.reason == why
    pool, res = custompool.add_lines([], "uno\n\ndos\nuno", lambda r: custompool.validate_query(r, qb))
    assert pool == ["uno", "dos"] and [r.get("reason") for r in res] == [None, None, "duplicate"]
    assert custompool.share(0) == 0 and custompool.share(3) == pytest.approx(0.15) and custompool.share(50) == 0.30
    rng = random.Random(1)
    assert custompool.draw_custom(0, rng) is False
    assert custompool.is_dispatchable_url("https://example.com/") and not custompool.is_dispatchable_url("http://10.0.0.1/")


def test_crawl_mixes_custom_sites(tmp_path):
    store = Store(tmp_path / "f.db")
    crawl = CrawlList("en", DomainBlocklist(), Health(store))
    rng = random.Random(0)
    seen = {crawl.next("COOKING", rng, custom_sites=["https://mysite.example.org/"] * 6)[0].custom for _ in range(60)}
    assert seen == {True, False}


# ---- custom DNS -----------------------------------------------------------------------------------------------------
def _response(name, ips):
    q = dns.build_query(name, 1)
    ans = b"".join(b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(ip) for ip in ips)
    return struct.pack(">HHHHHH", 0, 0x8180, 1, len(ips), 0, 0) + q[12:] + ans


def test_dns_wire_roundtrip():
    assert dns.parse_addresses(_response("example.com", ["93.184.216.34", "1.2.3.4"])) == ["93.184.216.34", "1.2.3.4"]
    with pytest.raises(ValueError):
        dns.parse_addresses(struct.pack(">HHHHHH", 0, 0x8182, 0, 0, 0, 0))  # SERVFAIL
    with pytest.raises(ValueError):
        dns.parse_addresses(b"\x00")


def test_dns_validation():
    assert dns.valid_doh_url("https://dns.example.net/dns-query")
    assert not dns.valid_doh_url("http://dns.example.net/dns-query")  # cleartext only on your own network
    assert dns.valid_doh_url("http://192.168.1.2/dns-query") and dns.valid_doh_url("http://dns.lan/dns-query")
    assert dns.valid_doh_url("http://dns.example.net/q", "10.0.0.5")
    assert not dns.valid_doh_url("https://u:p@dns.example.net/x")
    assert dns.parse_plain_server("192.168.1.2") == ("192.168.1.2", 53)
    assert dns.parse_plain_server("192.168.1.2:5353") == ("192.168.1.2", 5353)
    assert dns.parse_plain_server("[2001:db8::1]:53") == ("2001:db8::1", 53)
    assert dns.parse_plain_server("example.com") is None


def test_plain_resolver_against_a_local_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))

    def serve():
        for _ in range(2):
            data, addr = srv.recvfrom(512)
            srv.sendto(_response("example.com", ["93.184.216.34"] if data[-4:-2] == b"\x00\x01" else []), addr)
    threading.Thread(target=serve, daemon=True).start()
    r = dns.PlainResolver(("127.0.0.1", srv.getsockname()[1]))
    assert r.lookup("example.com") == ["93.184.216.34"]


def test_router_fallback_and_strict():
    now = [0.0]
    calls = []

    def system(host):
        calls.append(host)
        return ["1.1.1.1"]

    class Dead:
        def lookup(self, host):
            raise OSError("down")
    cfg = {"mode": "plain", "plain_server": "10.0.0.2"}
    loose = dns.Router(cfg, clock=lambda: now[0], system=system)
    loose.resolver = Dead()
    assert loose.lookup("a.example") == ["1.1.1.1"] and loose.down_until == dns.FALLBACK_HOLD_S
    assert loose.lookup("b.example") == ["1.1.1.1"]  # resolver not retried while it is held back
    strict = dns.Router(dict(cfg, strict=True), clock=lambda: now[0], system=system)
    strict.resolver = Dead()
    with pytest.raises(OSError):
        strict.lookup("c.example")
    assert "c.example" not in calls
    assert not dns.Router({"mode": "plain", "plain_server": "nonsense"}).active
    assert not dns.Router({"mode": "system"}).active


def test_proxy_refuses_blocked_and_private_destinations():
    async def go():
        router = dns.Router({"mode": "system"}, system=lambda h: ["10.0.0.9"] if h == "evil.example" else ["8.8.8.8"])
        proxy = dns.Proxy(router, DomainBlocklist().is_blocked_host)
        port = await proxy.start()
        out = {}
        for host in ("evil.example", "localhost", "192.168.1.1"):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
            await w.drain()
            out[host] = (await r.readline()).decode()
            w.close()
        await proxy.stop()
        return out
    out = asyncio.run(go())
    assert all("502" in line for line in out.values()), out


# ---- tracker probe and log export -----------------------------------------------------------------------------
def test_tracker_probe_verdicts():
    def lookup_blocking(host):
        if host == trackers.CONTROL_HOST:
            return ["1.2.3.4"]
        raise OSError("NXDOMAIN")
    assert trackers.probe(lookup_blocking)["state"] == "BLOCKED"
    assert trackers.probe(lambda h: ["1.2.3.4"])["state"] == "REACHABLE"

    def offline(host):
        raise OSError("no network")
    assert trackers.probe(offline)["state"] == "UNKNOWN"


def test_log_scrubbing():
    row = {"at": 1.0, "type": "SEARCH_QUERY", "category": "PETS", "success": True,
           "detail": "[PETS] my secret search words here · via bing", "meta": {"engine": "bing"}}
    out = logexport.render([row, dict(row, type="PERSONA_ROTATE", detail="mail me at a.b@example.com or 555-123-4567")])
    assert "secret" not in out and "[5 words]" in out and "via bing" in out
    assert "a.b@example.com" not in out and "555-123-4567" not in out
    assert "secret" in logexport.render([row], scrub=False)
