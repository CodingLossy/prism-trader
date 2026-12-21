"""Request-driven, operator-approved quotes for paired private devices."""
import re
import threading
import time
from datetime import datetime

from prism_trader import mobile
from prism_trader.watch.quality import assess

SYMBOL = re.compile(r"(?:[A-Z][A-Z0-9.-]{0,19}\.US|[1-9][0-9]{0,4}\.HK)")


def context():
    from longbridge.openapi import Config, QuoteContext
    return QuoteContext(Config.from_apikey_env())


class QuoteFeed:
    def __init__(self, accounts, specs, factory=context):
        self.symbols = {}
        self.factory = factory
        self.client = None
        self.lock = threading.Lock()
        self.cache = {}
        for spec in specs:
            name, _, symbol = spec.partition(":")
            if not accounts or not name or not SYMBOL.fullmatch(symbol):
                raise ValueError("请按账户指定报价标的，如 owner:700.HK")
            selected = self.symbols.setdefault(accounts.account_id(name), [])
            if symbol in selected or len(selected) >= 50:
                raise ValueError("每个账户最多配置 50 个不同标的")
            selected.append(symbol)

    def read(self, account):
        symbols = self.symbols.get(account)
        if not symbols:
            return None
        with self.lock:
            until, data = self.cache.get(account, (0, None))
            if time.monotonic() < until:
                return data
            try:
                if self.client is None:
                    self.client = self.factory()
                rows = self.client.quote(list(symbols))
                now = datetime.now(mobile.BJ)
                data = project(rows, symbols, now)
            except Exception:
                # Never propagate SDK diagnostics (may contain credentials).
                self.client = None
                data = {"status": "unavailable"}
            self.cache[account] = (time.monotonic() + 30, data)
            return data


def project(rows, symbols, now):
    by_symbol = {}
    for row in rows:
        if row.symbol not in symbols:
            continue
        if row.symbol in by_symbol:
            by_symbol[row.symbol] = None
        else:
            by_symbol[row.symbol] = row
    stocks = []
    for symbol in symbols:
        quote = by_symbol.get(symbol)
        item = {"symbol": symbol, "status": "missing"}
        stocks.append(item)
        if quote is None:
            continue
        try:
            stamp = quote.timestamp
            if not isinstance(stamp, datetime):
                continue
            # Longbridge 5.7 uses fromtimestamp(epoch, None): naive times are host-local.
            at = stamp.astimezone(mobile.BJ)
            if at > now:
                continue
            item["quote_at"] = at.isoformat()
            expiry = at + mobile.TTL
            if expiry <= now:
                item["status"] = "expired"
                continue
            px, prev = float(quote.last_done), float(quote.prev_close)
            check = assess(dict(last_price=px, prev_close=prev, high=float(quote.high),
                                low=float(quote.low), quote_time=at.strftime("%Y-%m-%d %H:%M:%S")),
                           now.replace(tzinfo=None))
            if check["blocked"]:
                item["status"] = "blocked"
                continue
            item.update(status="ok", price=px, change_pct=round((px / prev - 1) * 100, 2),
                        expires_at=expiry.isoformat())
        except (TypeError, AttributeError, ValueError, OverflowError, OSError):
            continue
    return {"status": "ok", "stocks": stocks}
