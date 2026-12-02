"""The README's numbers must match the code (a stale claim is a bug)."""
from pathlib import Path

from fauxx_py import health, targeting
from fauxx_py.cli import DEFAULT_PORT
from fauxx_py.crawl import MIN_DOMAIN_INTERVAL
from fauxx_py.personas import MAX_ROTATION_DAYS, MIN_ROTATION_DAYS
from fauxx_py.queries import CATEGORIES
from fauxx_py.store import DEFAULTS, INTENSITIES

README = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")


def test_intensities():
    assert "Low 12, Medium 60, High 200, Max 500" in README
    assert INTENSITIES == {"low": 12, "medium": 60, "high": 200, "max": 500}


def test_categories_rotation_hours_port():
    assert f"each of {len(CATEGORIES)} categories" in README
    assert f"rotates every {MIN_ROTATION_DAYS}-{MAX_ROTATION_DAYS} days" in README
    start, end = DEFAULTS["active_hours"]
    assert f"active hours ({start:02d}:00-{end}:00 by default)" in README
    assert f"http://127.0.0.1:{DEFAULT_PORT}/" in README


def test_rate_limit_and_backoff():
    assert f"one visit per domain every {int(MIN_DOMAIN_INTERVAL)} seconds" in README
    assert [health.hold_seconds("search_bot_wall", s) for s in (1, 2, 3, 4)] == [3600, 6 * 3600, 86400, 3 * 86400]
    assert "(an engine: 1 h, then 6 h, 1 day, 3 days)" in README


def test_layer_count():
    assert targeting.L1_CLOSE < 1 < targeting.L1_DISTANT
    assert "Fauxx's four layers" in README
