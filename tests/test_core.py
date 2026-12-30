import asyncio
import datetime as dt
import io
import json
import random
import zipfile

import pytest

from fauxx_py import assets, importers, personas, targeting
from fauxx_py.blocklist import DomainBlocklist, QueryBlocklist
from fauxx_py.crawl import CrawlList, capped_shares
from fauxx_py.hashing import pick
from fauxx_py.health import Health, hold_seconds
from fauxx_py.modules.pages import same_site_candidates
from fauxx_py.modules.search import is_challenge_url, search_url, select_links, session_bounds
from fauxx_py.pacing import Budget, DailyRhythm, Scheduler
from fauxx_py.queries import CATEGORIES, GrammarGenerator, MarkovGenerator, QueryBank, refine
from fauxx_py.store import Store


def test_categories_are_fauxx_32():
    assert len(CATEGORIES) == 32 and "COOKING" in CATEGORIES


def test_pick_is_deterministic_and_in_range():
    assert pick("p1", "d", 0, 7) == pick("p1", "d", 0, 7)
    assert all(0 <= pick(f"k{i}", "d", 0, 5) < 5 for i in range(200))


@pytest.mark.parametrize("tag", list(assets.LOCALES))
def test_query_blocklist_loads_for_every_locale(tag):
    assert not QueryBlocklist().load_failed(tag)


def test_query_blocklist_blocks_self_signal_and_fails_closed():
    qb = QueryBlocklist()
    assert qb.is_blocked("call 988 now", "en")
    assert not qb.is_blocked("easy weeknight dinner recipes", "en")
    assert qb.is_blocked("anything", "xx")  # unknown locale file -> every query blocked


def test_domain_blocklist():
    db = DomainBlocklist()
    assert db.is_url_blocked("http://192.168.1.1/")
    assert db.is_url_blocked("https://www.988lifeline.org/")
    assert db.is_url_blocked("file:///etc/passwd")
    assert not db.is_url_blocked("https://www.webmd.com/")


@pytest.mark.parametrize("tag", list(assets.LOCALES))
def test_generated_queries_never_blocked(tag):
    qb = QueryBlocklist()
    bank = QueryBank(qb)
    gen = GrammarGenerator(bank, MarkovGenerator(bank), 42)
    rng = random.Random(1)
    for cat in CATEGORIES:
        for _ in range(3):
            q = gen.generate(cat, tag, rng)
            assert q and not qb.is_blocked(q, tag)


def test_refine_keeps_topic():
    out = refine("trail running shoes", "en", 3, random.Random(3))
    assert len(out) == 3 and all("running" in r for r in out)


def test_targeting_normalized_and_layers_push_away():
    w = targeting.weights({"age_range": "AGE_25_34", "profession": "ENGINEER", "interests": ["GAMING"]},
                          {"google": ["TECHNOLOGY"]}, ["COOKING", "PETS", "AGRICULTURE"], {})
    assert abs(sum(w.values()) - 1) < 1e-3
    assert w["COOKING"] > w["TECHNOLOGY"] and w["COOKING"] > w["GAMING"]
    assert min(w.values()) > 0


def test_persona_far_from_user():
    user = {"age_range": "AGE_25_34", "profession": "ENGINEER", "region": "US_WEST"}
    w = targeting.weights(None, None, None, {})
    for seed in range(20):
        p = personas.generate("en", random.Random(seed), w, user)
        matches = sum([p.age_range == user["age_range"], p.profession == user["profession"], p.region == user["region"]])
        assert matches < 2 and len(p.interests) == 3
        assert 30 <= (p.expires_at - p.created_at) / 86400 <= 90
    assert personas.generate("es", random.Random(1), w, None).region


def test_search_habits_ranges():
    h = personas.SearchHabits.derive("persona-x", "es", ["google", "bing"])
    assert h.primary_engine in ("google", "bing") and 0.85 <= h.primary_share <= 0.95
    assert 0.15 <= h.refine_chance <= 0.45 and 0.65 <= h.click_chance <= 0.9


def test_importers_text_and_files():
    assert "GAMING" in importers.from_text("- Video Games\n2. Golf\nsome very long line " + "x" * 100)
    fb = {"label_values": [{"label": "x", "vec": [{"value": "Travel"}, {"value": "Video Games"}]}]}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ads_information/other_categories_used_to_reach_you.json", json.dumps(fb))
    platform, cats = importers.from_file("dyi.zip", buf.getvalue())
    assert platform == "facebook" and "GAMING" in cats
    platform, cats = importers.from_file("MyAdCenter.json", json.dumps({"advertisingTopics": ["Golf"]}).encode())
    assert platform == "google" and cats == ["SPORTS"]
    with pytest.raises(ValueError):
        importers.from_file("x.json", b"{}")


def test_search_urls_and_challenges():
    loc = assets.locale("es")
    assert search_url("google", "a b", loc) == "https://www.google.com/search?q=a+b&hl=es&gl=ES"
    assert search_url("yahoo", "a", loc).startswith("https://es.search.yahoo.com/")
    assert is_challenge_url("https://www.google.com/sorry/index?continue=x")
    assert is_challenge_url("https://yandex.com/showcaptcha?x")
    assert not is_challenge_url("https://www.google.com/search?q=x")
    assert session_bounds(60) == (3, 2) and session_bounds(500) == (0, 0)


def test_select_links_filters_engines_and_uncurated():
    hrefs = ["https://www.google.com/x", "https://www.webmd.com/a", "https://www.webmd.com/b", "https://evil.example.org/",
             "https://www.allrecipes.com/r"]
    allowed = {"www.webmd.com", "www.allrecipes.com"}
    out = select_links(hrefs, random.Random(0), 5, lambda h: h in allowed, lambda u: False)
    assert set(out) == {"https://www.webmd.com/a", "https://www.allrecipes.com/r"}


def test_same_site_candidates_skip_accounts_and_files():
    hrefs = ["https://www.site.com/login", "https://site.com/news/story-one", "https://site.com/cart?add-to-cart=3",
             "https://other.com/x", "https://site.com/file.pdf", "https://site.com/news/story-two#c"]
    out = same_site_candidates(hrefs, "https://www.site.com/", set(), lambda u: False, lambda t: False)
    assert out == ["https://site.com/news/story-one", "https://site.com/news/story-two"]


def test_capped_shares():
    s = capped_shares({"a": 100, "b": 1, "c": 1, "d": 1, "e": 1})
    assert abs(sum(s.values()) - 1) < 1e-9 and s["a"] == pytest.approx(0.3)


def test_health_holds(tmp_path):
    store = Store(tmp_path / "f.db")
    now = [1000.0]
    h = Health(store, clock=lambda: now[0])
    h.failure("s:google", "search_bot_wall")
    assert h.held("s:google")
    h.failure("d:x.com", "bot_wall")
    assert not h.held("d:x.com")  # first site bot wall: no hold
    assert hold_seconds("search_bot_wall", 2) == 6 * 3600
    h.success("s:google")
    assert not h.held("s:google")


def test_crawl_list_and_rate_limit(tmp_path):
    store = Store(tmp_path / "f.db")
    now = [5000.0]
    crawl = CrawlList("en", DomainBlocklist(), Health(store, clock=lambda: now[0]), clock=lambda: now[0])
    rng = random.Random(2)
    entry, wait = crawl.next("COOKING", rng, "persona-1", ["COOKING", "PETS", "TRAVEL"])
    assert entry.category == "COOKING" and wait == 0
    crawl.mark_visited(entry.domain)
    assert crawl.last_visit[entry.domain] == now[0]
    assert len(crawl.dependencies("unknown.example", rng)) >= 3


def _habits():
    return personas.SessionHabits.derive("persona-pace")


def test_rhythm_nothing_outside_window_and_week_mean():
    r = DailyRhythm(_habits(), (7, 23))
    assert r.pace(dt.datetime(2026, 12, 2, 3, 0)) == 0
    monday = dt.date(2026, 11, 30)
    assert sum(r.day_factor(monday + dt.timedelta(days=i)) for i in range(7)) / 7 <= 1.0 + 1e-9
    day = dt.date(2026, 12, 2)
    total = r.accrued(dt.datetime.combine(day, dt.time(7)), dt.datetime.combine(day, dt.time(23)), step=300)
    assert total == pytest.approx(r.day_factor(day) * 16, rel=0.1)


def test_budget_capacity_and_scheduler():
    r = DailyRhythm(_habits(), (0, 24))
    now = dt.datetime(2026, 12, 2, 13, 0)
    b = Budget(r, 60, now)
    assert b.balance <= b.capacity == 60
    s = Scheduler(_habits(), random.Random(0))
    delay, new_topic = s.next_delay(b, now, 0)
    assert delay >= 0
    b.balance = 0
    delay, _ = s.next_delay(b, now, 0)
    assert delay >= 60
    assert s.next_delay(b, now, 999)[0] == 300  # hourly ceiling


def test_reads_from_several_threads_do_not_mix(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = Store(tmp_path / "t.db")
    for n in range(20):
        store.set(f"k{n}", n)
    read = lambda i: all(store.get(f"k{n}") == n for n in range(20) for _ in range(20))
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(read, range(40)))


def test_dns_noise_says_why_it_failed(tmp_path):
    from fauxx_py.engine import Engine, reason
    from fauxx_py.modules.dns_noise import DnsNoiseModule
    from fauxx_py.store import Store

    async def nothing(host):
        return None
    result = asyncio.run(DnsNoiseModule(Engine(Store(tmp_path / "d.db"), tmp_path), nothing).run("COOKING", random.Random(1)))
    assert not result["success"] and reason(result) == "the name does not resolve"
