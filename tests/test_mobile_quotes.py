from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from prism_trader.mobile import BJ
from prism_trader.mobile_quotes import QuoteFeed, project

NOW = datetime(2026, 12, 15, 11, tzinfo=BJ)


def quote(**changes):
    row = dict(symbol="ABC.US", last_done=11, prev_close=10, high=12, low=9, timestamp=NOW)
    return SimpleNamespace(**{**row, **changes})


def test_price_and_age_are_bound_to_the_exchange():
    now = NOW + timedelta(minutes=4)
    item = project([quote(), quote(symbol="OTHER.US")], ["ABC.US"], now)["stocks"]
    assert item == [dict(symbol="ABC.US", price=11, change_pct=10, quote_at=NOW.isoformat(),
                        expires_at=(NOW+timedelta(minutes=15)).isoformat(), status="ok")]
    for rows in ([], [quote(),quote()], [quote(timestamp=NOW-timedelta(hours=1))],
                 [quote(timestamp=NOW+timedelta(days=1))], [quote(high=9)],
                 [quote(prev_close=0)], [quote(last_done=float("inf"))]):
        assert "price" not in project(rows, ["ABC.US"], now)["stocks"][0]


def test_sdk_host_local_timestamps():
    local = datetime.fromtimestamp(NOW.timestamp())
    for stamp in (local, NOW.astimezone(timezone.utc)):
        assert project([quote(timestamp=stamp)], ["ABC.US"], NOW)["stocks"][0]["quote_at"] == NOW.isoformat()
    for delta in (1, -900):
        stamp = datetime.fromtimestamp(NOW.timestamp() + delta)
        assert "price" not in project([quote(timestamp=stamp)], ["ABC.US"], NOW)["stocks"][0]


def test_on_demand_only_allowlisted_symbols_and_cache():
    seen = []
    class Fake:
        def quote(self, symbols):
            seen.append(symbols)
            return [quote(timestamp=datetime.now(BJ))]
    accounts = SimpleNamespace(account_id=lambda name: name)
    feed = QuoteFeed(accounts, ["alpha:ABC.US","beta:700.HK"], Fake)
    assert feed.read("other") is None and not seen
    assert feed.read("alpha")["stocks"][0]["price"] == 11
    assert feed.read("alpha")["stocks"][0]["symbol"] == "ABC.US"
    assert feed.read("beta")["stocks"] == [{"symbol":"700.HK","status":"missing"}]
    assert seen == [["ABC.US"], ["700.HK"]]
    with pytest.raises(ValueError):
        QuoteFeed(accounts, ["alpha:../x"], Fake)
    broken = QuoteFeed(accounts, ["alpha:ABC.US"], lambda: 1/0)
    assert broken.read("alpha") == {"status":"unavailable"}
