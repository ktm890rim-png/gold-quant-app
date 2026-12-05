"""Spot quote cache and API contract tests using a deterministic fetcher."""
from datetime import datetime, timezone
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.quotes import SpotPoller
from app.api import quotes_routes


class FakeClock:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeFetcher:
    def __init__(self, *results):
        self.results = list(results)

    def __call__(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def test_spot_poller_keeps_last_good_quote_and_reports_upstream_age():
    now = 1_800_000_000.0
    clock = FakeClock(now)
    fetcher = FakeFetcher(
        {"price": 2401.25, "updatedAt": iso(now)},
        TimeoutError("upstream timeout"),
    )
    poller = SpotPoller(fetcher=fetcher, clock=clock)

    empty = poller.snapshot()
    assert empty["price"] is None
    assert empty["live"] is False
    assert empty["stale_seconds"] is None

    assert poller.poll_once() is True
    first = poller.snapshot()
    assert first["price"] == 2401.25
    assert first["live"] is True
    assert first["source"] == "gold-api.com"
    assert first["updated_at"] == iso(now)
    assert first["fetched_at"] == iso(now)

    clock.advance(5)
    assert poller.poll_once() is False
    cached = poller.snapshot()
    assert cached["price"] == first["price"]
    assert cached["updated_at"] == first["updated_at"]
    assert cached["fetched_at"] == first["fetched_at"]
    assert cached["stale_seconds"] == 5
    assert cached["live"] is True

    clock.advance(6)
    stale = poller.snapshot()
    assert stale["price"] == first["price"]
    assert stale["stale_seconds"] == 11
    assert stale["live"] is False


def test_spot_poller_rejects_invalid_price_and_marks_old_upstream_stale():
    now = 1_800_000_000.0
    clock = FakeClock(now)
    poller = SpotPoller(
        fetcher=FakeFetcher(
            {"price": 0, "updatedAt": iso(now)},
            {"price": "2410.5", "updated_at": iso(now - 12)},
        ),
        clock=clock,
    )

    assert poller.poll_once() is False
    assert poller.snapshot()["price"] is None
    assert poller.poll_once() is True
    stale = poller.snapshot()
    assert stale["price"] == 2410.5
    assert stale["stale_seconds"] == 12
    assert stale["live"] is False


def test_quote_routes_include_both_sources_and_never_fill_offline_broker_prices():
    now = 1_800_000_000.0
    poller = SpotPoller(
        fetcher=FakeFetcher({"price": 2405.5, "updatedAt": iso(now)}),
        clock=lambda: now,
    )
    assert poller.poll_once() is True
    quotes_routes.set_spot_poller(poller)
    quotes_routes.set_gateway_client(object())
    try:
        offline = quotes_routes.dispatch("GET", "/quotes/broker")
        assert offline == {"live": False, "reason": "gateway_offline"}

        class Gateway:
            def get_tick(self, symbol):
                assert symbol == "XAUUSD"
                return {"bid": 2400.1, "ask": 2400.4,
                        "broker_label": "Example MT5", "time": now}

        quotes_routes.set_gateway_client(Gateway())
        dual = quotes_routes.dispatch("GET", "/quotes/dual")
        assert dual["spot"]["price"] == 2405.5
        broker = dual["broker"]
        assert broker["live"] is True
        assert broker["bid"] == 2400.1 and broker["ask"] == 2400.4
        assert math.isclose(broker["spread"], 0.3)
        assert broker["broker_label"] == "Example MT5"
        assert broker["updated_at"] == iso(now)
    finally:
        quotes_routes.reset_state()
