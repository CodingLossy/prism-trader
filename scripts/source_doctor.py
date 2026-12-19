"""Prepare or diagnose one market without modifying live quotes or triggering delivery."""
import argparse
import json
import os
import tempfile
import tomllib
from datetime import date, timedelta
from pathlib import Path

from prism_trader.data import byok
from prism_trader.ops import agent_daily as job
from prism_trader.paper.risk import KillSwitch
from prism_trader.pools import load_pool


def template(code, symbols, provider, file, start):
    lines = ['symbols = ' + json.dumps(symbols, ensure_ascii=False), 'channels = []']
    if provider:
        lines.extend([f'provider = "{provider}"', f'start = {start.isoformat()}'])
    else:
        if "://" in file:
            raise ValueError("local file required")
        lines.append("file = " + json.dumps(file, ensure_ascii=False))
    text = "\n".join(lines) + "\n"
    job.validate_config(code, tomllib.loads(text))
    return text


def diagnose(code, cfg, probe=False):
    stamp = job.now()
    day = job.window(code, stamp)
    symbols = [job.BENCHMARKS[code], *cfg["symbols"]]
    info = dict(market=code, symbols=len(symbols)-1, benchmark=symbols[0],
                target=str(day) if day else None, network=False, scope="configuration")
    if KillSwitch(Path("data/paper/kill_switch.json")).status()["active"]:
        return dict(info, status="halted")
    if code == "HK":
        try:
            lots = load_pool(cfg.get("pool", "default")).lot_sizes
        except (OSError, ValueError, KeyError, TypeError):
            return dict(info, status="invalid_pool")
        invalid = sum(type(lots.get(symbol)) is not int or lots[symbol] <= 0 for symbol in cfg["symbols"])
        if invalid:
            return dict(info, status="invalid_lots", invalid_lots=invalid)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(cfg["file"]) if "file" in cfg else None
        if "provider" in cfg:
            job.load_env_file()
            provider = cfg["provider"]
            keys = (["PRISM_DAILY_URL", "PRISM_DAILY_SOURCE", "PRISM_DAILY_KEY"] if provider == "api"
                    else ["LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET", "LONGBRIDGE_ACCESS_TOKEN"])
            missing = [k for k in keys if not os.environ.get(k, "").strip()]
            if missing:
                return dict(info, status="missing_credentials", missing=missing)
            if provider == "api":
                byok.DailyAPI()
            end = day or stamp.tz_convert(job.MARKETS[code].tz).date()
            if cfg["start"] > end:
                return dict(info, status="future_start")
            if not probe:
                return dict(info, status="configured", provider=provider)
            path = Path(tmp) / "probe.parquet"
            # Probe one instrument plus its benchmark. Never replace a scheduled snapshot.
            byok.sync(provider, [symbols[1]], max(cfg["start"], end-timedelta(days=30)), end, path)
            symbols = symbols[:2]
            info.update(network=True, scope="first_symbol_and_benchmark")
        else:
            info.update(scope="all_symbols_and_benchmark")
        daily = job.daily_source(path, cfg.get("source"), cfg.get("adjust"))
        db = Path("data/market.duckdb")
        if not daily.available(db):
            return dict(info, status="missing_database")
        frames, flags, basis = daily.load(db, symbols, as_of=stamp)
        missing = sum(frame.empty for frame in frames.values())
        behind = sum(not frame.empty and frame.index[-1] != job.close_timestamp(day, job.MARKETS[code])
                     for frame in frames.values()) if day else None
        short = sum(len(f) < 21 for f in frames.values())
        if missing or behind or len(flags) or basis["missing_vs_market_union"] or (short and not info["network"]):
            status = "review"
        elif info["network"]:
            status = "probe_ok"
        elif day is None:
            status = "outside_window"
        else:
            status = "checked"
        return dict(info, status=status, daily=basis,
                    missing=missing, stale=behind, short_history=short)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=["US", "HK"], required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--provider", choices=["api", "longbridge"])
    mode.add_argument("--file")
    parser.add_argument("--symbol", action="append")
    parser.add_argument("--start", type=date.fromisoformat, default=date(2018, 1, 1))
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    try:
        if args.provider or args.file:
            if not args.symbol or args.probe:
                parser.error("生成配置需要 --symbol，请另行执行 --probe")
            text = template(args.market, args.symbol, args.provider, args.file, args.start)
            if args.write:
                dest = Path(f"data/agent-{args.market.lower()}.toml")
                dest.parent.mkdir(exist_ok=True)
                with dest.open("x", encoding="utf8") as output:
                    output.write(text)
                print("已创建配置，请再次使用 --market 检查。")
            else:
                print(text, end="")
            return 0
        if args.write or args.symbol:
            parser.error("新建配置请选择 --provider 或 --file")
        report = diagnose(args.market, job.config(args.market), args.probe)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        return int(report["status"] not in ("checked", "configured", "probe_ok"))
    except FileExistsError:
        parser.error("配置已存在，请检查原文件。")
    except Exception:
        parser.error("检查失败，请核对配置文件、数据口径及授权。未更新正式快照。")


if __name__ == "__main__":
    raise SystemExit(main())
