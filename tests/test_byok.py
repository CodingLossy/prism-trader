import json
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest

from prism_trader import mobile_study
from prism_trader.cli import build_parser
from prism_trader.data import byok, longbridge_source
from prism_trader.data.daily import DailySource
from prism_trader.data.demo_source import demo_daily_bars

START = date(2024, 1, 2)
END = date(2024, 1, 5)


def test_doctor_probe_is_opt_in_and_disposable(api, monkeypatch, tmp_path):
    from scripts import source_doctor as doctor
    import tomllib

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(doctor.job, "now", lambda: pd.Timestamp("2024-01-05T21:30Z"))
    cfg = tomllib.loads(doctor.template("US", ["ABC.US", "XYZ.US"], "api", None, START))
    assert doctor.diagnose("US", cfg)["status"] == "configured"
    assert api.calls == []
    report = doctor.diagnose("US", cfg, True)
    assert report["network"] and report["daily"]["available"] == 2
    assert report["status"] == "probe_ok" and report["scope"] == "first_symbol_and_benchmark"
    assert report["short_history"] == 2
    assert api.calls == ["ABC.US", "SPY.US"]
    assert not list(tmp_path.iterdir())
    assert "test-only" not in json.dumps(report)
    monkeypatch.delenv("PRISM_DAILY_KEY")
    assert doctor.diagnose("US", cfg)["missing"] == ["PRISM_DAILY_KEY"]


def test_doctor_halt_precedes_network(api, tmp_path, monkeypatch):
    from scripts import source_doctor as doctor

    monkeypatch.chdir(tmp_path)
    switch = tmp_path / "data/paper/kill_switch.json"
    switch.parent.mkdir(parents=True)
    switch.write_text('{"active":true,"reason":"private"}')
    report = doctor.diagnose("US", {"symbols": ["ABC.US"], "provider": "api", "start": START}, True)
    assert report["status"] == "halted" and not api.calls
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize("code,symbol,benchmark,hour", [
    ("US", "PRIVATE.US", "SPY.US", 21), ("HK", "700.HK", "2800.HK", 8),
])
def test_doctor_local_checks_and_settlement(code, symbol, benchmark, hour, tmp_path, monkeypatch, capsys):
    import sys
    from pathlib import Path
    from scripts import source_doctor as doctor

    monkeypatch.chdir(tmp_path)
    Path("data").mkdir()
    Path(f"data/agent-{code.lower()}.toml").write_text(
        doctor.template(code, [symbol], None, "bars.csv", START))
    monkeypatch.setattr(sys, "argv", ["doctor", "--market", code, "--probe"])
    stamp = pd.Timestamp("2025-02-07", tz="UTC") + pd.Timedelta(hours=hour, minutes=20)
    monkeypatch.setattr(doctor.job, "now", lambda: stamp)
    pools = Path("config/pools.toml")

    def check(status):
        assert doctor.main() == int(status != "checked")
        output = capsys.readouterr().out
        assert symbol not in output
        report = json.loads(output)
        assert report["status"] == status and not report["network"]
        return report

    if code == "HK":
        check("invalid_pool")
        pools.parent.mkdir()
        for lot in ("true", "0", "-1", "1.5", "100"):
            pools.write_text(f'[pools.default]\nsymbols = ["{symbol}"]\n[pools.default.lot_sizes]\n"{symbol}" = {lot}\n')
            if lot != "100":
                assert check("invalid_lots")["invalid_lots"] == 1

    def write(days):
        Path("bars.csv").write_text(
            "symbol,trade_date,source,adjust,open,high,low,close\n" +
            "".join(f"{s},{d.date()},fixture,ratio,100,110,90,101\n"
                    for d in days for s in (benchmark, symbol)))

    days = pd.bdate_range(end="2025-02-07", periods=22)
    write(days[-20:])
    assert check("review")["short_history"] == 2
    write(days[:-1])
    assert check("review")["stale"] == 2
    write(days)
    assert check("checked")["daily"]["available"] == 2
    stamp += pd.Timedelta(days=1)
    assert check("outside_window")["target"] is None
    assert not Path("results").exists() and not list(Path("data").glob("*.sqlite"))
    stamp -= pd.Timedelta(days=1)
    result = doctor.job.poll(code, Path("unused.duckdb"), pools, "execute")
    assert result["status"] == "ok"
    assert doctor.job.poll(code, Path("unused.duckdb"), pools, "execute") == result


def test_doctor_never_overwrites_config(tmp_path, monkeypatch):
    import sys
    from scripts import source_doctor as doctor

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["doctor", "--market", "US", "--file", "demo.csv",
                                     "--symbol", "ABC.US", "--write"])
    assert doctor.main() == 0
    assert doctor.job.config("US")["channels"] == []
    with pytest.raises(SystemExit):
        doctor.main()
    with pytest.raises(ValueError):
        doctor.template("HK", ["ABC.US"], "api", None, START)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("PRISM_DAILY_URL", "https://fixture.invalid/bars")
    monkeypatch.setenv("PRISM_DAILY_KEY", "test-only")
    monkeypatch.setenv("PRISM_DAILY_SOURCE", "example")

    class Client:
        calls = []
        status = 200
        adjust = "ratio"
        invalid = False

        def __init__(self, host, port, timeout):
            assert host == "fixture.invalid" and timeout > 0

        def request(self, method, path, headers):
            assert method == "GET" and "test-only" not in path
            assert headers["Authorization"] == "Bearer test-only"
            args = parse_qs(urlsplit(path).query)
            assert args["adjust"] == ["ratio"] and args["frequency"] == ["1d"]
            self.symbol = args["symbol"][0]
            self.end = date.fromisoformat(args["end"][0])
            self.calls.append(self.symbol)

        def getresponse(self):
            return self

        def read(self, limit):
            assert limit <= byok.MAX_BYTES + 1
            rows = [dict(trade_date=d.date().isoformat(), open=10, high=12, low=9,
                         close=0 if self.invalid else 11) for d in pd.bdate_range(START, self.end)]
            return json.dumps(dict(symbol=self.symbol, frequency="1d", adjust=self.adjust,
                                   bars=rows, ignored="test-only")).encode()

        def close(self):
            pass

    monkeypatch.setattr(byok, "HTTPSConnection", Client)
    return Client


def test_atomic_sync_and_authorized_refresh(api, tmp_path, capsys):
    path = tmp_path / "bars.parquet"
    command = build_parser().parse_args(["daily-sync", "--provider", "api", "--start", str(START),
                                         "--end", str(END), "--symbol", "ABC.US", "--output", str(path)])
    assert command.func(command) == 0
    assert api.calls == ["ABC.US", "SPY.US"]
    report = capsys.readouterr().out
    assert "test-only" not in report and b"test-only" not in path.read_bytes()
    assert json.loads(report)["source"] == "api.example"
    current = mobile_study.provider(tmp_path, ["ABC.US"], daily=DailySource.from_file(path), daily_file=path)
    first = current()
    assert first["stocks"]["ABC.US"]["analog"]["session"] == str(END)
    assert current() is first
    with pytest.raises(ValueError):
        byok.sync("api", ["ABC.US"], START, END, path)
    byok.sync("api", ["ABC.US"], START, date(2024, 1, 8), path, replace=True)
    assert current()["stocks"]["ABC.US"]["analog"]["session"] == "2024-01-08"
    before = path.read_bytes()
    with pytest.raises(ValueError):
        byok.sync("api", ["ABC.US"], START, END, path, replace=True)
    api.invalid = True
    with pytest.raises(ValueError):
        byok.sync("api", ["ABC.US"], START, END, path, replace=True)
    assert before == path.read_bytes()
    data = pd.read_parquet(path)
    data.assign(source="different").to_parquet(path)
    with pytest.raises(ValueError):
        current()


@pytest.mark.parametrize("url", ["http://fixture.invalid", "https://a@fixture.invalid",
                                 "https://fixture.invalid/?token=test-only", "https://fixture.invalid/#frag"])
def test_no_unsafe_destination(api, monkeypatch, tmp_path, url):
    monkeypatch.setenv("PRISM_DAILY_URL", url)
    with pytest.raises(ValueError) as exc:
        byok.sync("api", ["ABC.US"], START, END, tmp_path / "daily.parquet")
    assert not api.calls and "test-only" not in str(exc.value)


def test_no_redirect_fallback_or_provider_error_leak(api, tmp_path, monkeypatch):
    path = tmp_path / "bars.parquet"
    for api.status, api.adjust in [(302, "ratio"), (401, "ratio"), (200, "none")]:
        with pytest.raises(ValueError):
            byok.sync("api", ["ABC.US"], START, END, path)
    assert api.calls == ["ABC.US"] * 3
    def fail(*args, **kwargs):
        raise RuntimeError("test-only")
    monkeypatch.setattr(api, "request", fail)
    with pytest.raises(ValueError) as exc:
        byok.sync("api", ["ABC.US"], START, END, path)
    assert "test-only" not in str(exc.value) and not path.exists()


def test_cutoff_precedes_provider_adjustment(api, tmp_path, monkeypatch):
    class Clock:
        @classmethod
        def now(cls, tz=None):
            return pd.Timestamp("2024-01-05T10:00:00Z")

    monkeypatch.setattr(byok, "datetime", Clock)
    path = tmp_path / "daily.parquet"
    byok.sync("api", ["700.HK", "ABC.US"], START, END, path)
    bars = pd.read_parquet(path)
    last = bars.groupby("symbol").trade_date.max()
    assert last["700.HK"] == END and last["ABC.US"] == date(2024, 1, 4)


def test_longbridge_keeps_market_bases_separate(tmp_path, monkeypatch):
    class Quotes:
        calls = []
        mismatch = False

        def daily_bars(self, symbol, start, end, adjust):
            self.calls.append((symbol, adjust))
            frame = demo_daily_bars(symbol, start, end)
            return frame.iloc[1:] if self.mismatch and adjust == "none" else frame

    monkeypatch.setattr(longbridge_source, "LongbridgeSource", Quotes)
    path = tmp_path / "bars.parquet"
    result = byok.sync("longbridge", ["700.HK", "ABC.US"], START, END, path)
    assert result["available"] == 4 and result["source"] == "longbridge.ratio"
    assert ("700.HK", "none") in Quotes.calls and ("ABC.US", "none") not in Quotes.calls
    Quotes.mismatch = True
    with pytest.raises(ValueError):
        byok.sync("longbridge", ["700.HK"], START, END, tmp_path / "bad.parquet")
