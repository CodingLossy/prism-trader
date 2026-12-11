"""本地行情库（DuckDB）。

设计原则（参考 PrismQuant 的 point-in-time 思路）：

1. **只追加，不修改**。重新拉取同一段数据会写入新版本，旧版本保留。
   前复权价格会因为后来的分红、拆股而整体改变，覆盖写入会让你无法复现
   "当时手上的数据"。
2. **每条数据记录入库时间** ``ingested_at``。``as_of`` 查询只返回
   在那个时刻之前已经入库的版本，用来复现历史上任意一次研究。
3. **每根日线记录可知时间** ``ts_close``（当日收盘时刻）。
   ``as_of`` 同时会过滤掉在那个时刻还没收盘的K线。
4. **入库前做质量检查**，不合格的行不入库，问题记录在 ``data_issues`` 表。

时间一律以 UTC 纳秒整数存储，避免时区换算出错。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from prism_trader.markets import close_timestamp, split_symbol

BAR_COLUMNS = ["open", "high", "low", "close", "volume", "turnover"]

_BARS_DDL = """
CREATE TABLE IF NOT EXISTS {table} (
    symbol        VARCHAR NOT NULL,
    trade_date    DATE    NOT NULL,
    ts_close_ns   BIGINT  NOT NULL,   -- 当日收盘时刻（UTC 纳秒），即这根K线的"可知时间"
    open          DOUBLE  NOT NULL,
    high          DOUBLE  NOT NULL,
    low           DOUBLE  NOT NULL,
    close         DOUBLE  NOT NULL,
    volume        DOUBLE,
    turnover      DOUBLE,
    adjust        VARCHAR NOT NULL,   -- 'none' 不复权 / 'forward' 长桥前复权 / 'ratio' 等比前复权（本地计算）
    source        VARCHAR NOT NULL,   -- 'longbridge' / 'tencent' / 'yahoo' / 'derived' / 'demo'
    batch_id      VARCHAR NOT NULL,
    ingested_at_ns BIGINT NOT NULL    -- 入库时刻（UTC 纳秒）
);
"""

# daily_bars：回测、模拟盘使用的主数据（长桥；长桥不可用时也可以是腾讯备用数据）
# ref_bars：只用于交叉核对的第二数据源（腾讯、Yahoo），永远不会被回测读到
BAR_TABLES = ("daily_bars", "ref_bars")

_SCHEMA = "".join(_BARS_DDL.format(table=t) for t in BAR_TABLES) + """
CREATE TABLE IF NOT EXISTS ingest_batches (
    batch_id       VARCHAR PRIMARY KEY,
    source         VARCHAR NOT NULL,
    adjust         VARCHAR NOT NULL,
    ingested_at_ns BIGINT  NOT NULL,
    symbols        VARCHAR NOT NULL,
    start_date     DATE,
    end_date       DATE,
    rows_written   BIGINT  NOT NULL,
    rows_rejected  BIGINT  NOT NULL,
    note           VARCHAR
);
CREATE TABLE IF NOT EXISTS instruments (
    symbol         VARCHAR PRIMARY KEY,
    lot_size       INTEGER NOT NULL,   -- 每手股数，港股各不相同
    updated_at_ns  BIGINT  NOT NULL
);
CREATE TABLE IF NOT EXISTS data_flags (
    symbol         VARCHAR NOT NULL,
    trade_date     DATE    NOT NULL,
    kind           VARCHAR NOT NULL,   -- 价格不一致 / 长桥缺失
    detail         VARCHAR NOT NULL,
    source         VARCHAR NOT NULL,   -- 'xcheck'（交叉核对）
    flagged_at_ns  BIGINT  NOT NULL
);
CREATE TABLE IF NOT EXISTS data_issues (
    batch_id   VARCHAR NOT NULL,
    symbol     VARCHAR NOT NULL,
    trade_date DATE,
    issue      VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS macro_series (
    series_id      VARCHAR NOT NULL,
    obs_date       DATE    NOT NULL,
    value          DOUBLE  NOT NULL,
    source         VARCHAR NOT NULL,
    ingested_at_ns BIGINT  NOT NULL
);
"""

ADJUST_TYPES = ("none", "forward", "ratio")


@dataclass
class IngestResult:
    batch_id: str
    rows_written: int
    rows_rejected: int
    issues: list[tuple[str, date | None, str]]
    rows_unchanged: int = 0  # 和库里最新版本完全相同、因此没有重复写入的行


# 高低价偏差在这个比例以内视为四舍五入误差，自动修正
OHLC_FIX_TOLERANCE = 0.002


def _ohlc(r) -> str:
    return f"O={r['open']:g} H={r['high']:g} L={r['low']:g} C={r['close']:g}"


def validate_bars(
    symbol: str,
    df: pd.DataFrame,
    *,
    allow_non_positive: bool = False,
) -> tuple[pd.DataFrame, list[tuple[str, date | None, str]]]:
    """检查一只股票的日线，返回 (合格的行, 问题列表)。

    ``df`` 需要有 ``trade_date`` 列和 OHLC 列。
    ``allow_non_positive=True`` 仅用于港股长桥减法前复权（高分红股早年可能被减为 0 或负数，
    留给 ``adjust.ratio_adjust`` 重建等比前复权使用）。
    """
    issues: list[tuple[str, date | None, str]] = []
    df = df.copy()
    bad = pd.Series(False, index=df.index)

    prices = df[["open", "high", "low", "close"]]
    rule = prices.isna().any(axis=1)
    for d in df.loc[rule & ~bad, "trade_date"]:
        issues.append((symbol, d, "价格缺失"))
    bad |= rule

    if not allow_non_positive:
        rule = (prices <= 0).any(axis=1) & ~bad
        for d in df.loc[rule, "trade_date"]:
            issues.append((symbol, d, "价格小于等于 0"))
        bad |= rule

    rule = (pd.to_datetime(df["trade_date"]).dt.dayofweek >= 5) & ~bad
    for _, r in df.loc[rule].iterrows():
        issues.append((symbol, r["trade_date"], f"日期落在周末，不是交易日 {_ohlc(r)}"))
    bad |= rule

    # 最高价/最低价没有包住开收盘价。偏差很小（复权四舍五入造成）就修正后保留，
    # 偏差大说明这根K线本身有问题，拒绝入库
    top = df[["open", "close", "low"]].max(axis=1)
    bottom = df[["open", "close", "high"]].min(axis=1)
    denom_top = top.abs().clip(lower=1.0) if allow_non_positive else top
    denom_bot = bottom.abs().clip(lower=1.0) if allow_non_positive else bottom
    gap = pd.concat([(top - df["high"]) / denom_top, (df["low"] - bottom) / denom_bot], axis=1).max(axis=1)
    broken = (gap > 0) & ~bad
    fixable = broken & (gap <= OHLC_FIX_TOLERANCE)
    for i, r in df.loc[fixable].iterrows():
        issues.append((symbol, r["trade_date"], f"高低价偏差 {gap[i]:.3%}，已修正后入库 {_ohlc(r)}"))
    df.loc[fixable, "high"] = df.loc[fixable, ["open", "high", "close", "low"]].max(axis=1)
    df.loc[fixable, "low"] = df.loc[fixable, ["open", "high", "close", "low"]].min(axis=1)
    rule = broken & ~fixable
    for i, r in df.loc[rule].iterrows():
        issues.append((symbol, r["trade_date"], f"高低价与开收盘价矛盾（偏差 {gap[i]:.2%}），拒绝 {_ohlc(r)}"))
    bad |= rule

    if "volume" in df:
        rule = (df["volume"] < 0) & ~bad
        for d in df.loc[rule, "trade_date"]:
            issues.append((symbol, d, "成交量为负"))
        bad |= rule

    rule = df.duplicated("trade_date", keep="first") & ~bad
    for d in df.loc[rule, "trade_date"]:
        issues.append((symbol, d, "同一交易日重复出现，保留第一条"))
    bad |= rule

    return df.loc[~bad], issues


def _table(reference: bool) -> str:
    return "ref_bars" if reference else "daily_bars"


class BarStore:
    """DuckDB 行情库。``path=":memory:"`` 可用于测试。"""

    def __init__(self, path: str | Path = "data/market.duckdb", *, read_only: bool = False) -> None:
        """``read_only=True``：只读打开（MCP 服务器用），不建表、不能写入；库文件必须已存在。"""
        if read_only:
            if str(path) == ":memory:" or not Path(path).exists():
                raise FileNotFoundError(f"行情库不存在：{path}。先运行 prism-trader fetch")
            self.con = duckdb.connect(str(path), read_only=True)
            return
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.con.execute(_SCHEMA)

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> BarStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ 写入

    def ingest(
        self,
        bars: dict[str, pd.DataFrame],
        *,
        source: str,
        adjust: str,
        note: str | None = None,
        ingested_at: pd.Timestamp | None = None,
        skip_unchanged: bool = True,
        reference: bool = False,
    ) -> IngestResult:
        """写入一批日线。``bars`` 为 {股票代码: DataFrame}。

        DataFrame 需要 ``trade_date`` 列（date）和 open/high/low/close，
        volume、turnover 可选。``ingested_at`` 只在测试或补录时手动指定。

        ``skip_unchanged``：和库里最新版本完全相同的行不再重复写入。
        前复权价格会因分红整体变化，所以每天都要重拉全部历史；
        没有这一步，库的体积会每天翻一倍。跳过的行最新版本仍是旧行，as-of 查询不受影响。

        ``reference=True`` 写入核对表 ref_bars（第二数据源），不影响回测数据。
        """
        if adjust not in ADJUST_TYPES:
            raise ValueError(f"adjust 只能是 {ADJUST_TYPES}，收到 {adjust!r}")
        table = _table(reference)
        batch_id = uuid.uuid4().hex[:12]
        ts_ingest = (ingested_at or pd.Timestamp.now(tz="UTC")).value

        frames, all_issues = [], []
        rejected = 0
        unchanged = 0
        dates: list[date] = []
        for symbol, raw in bars.items():
            _, market = split_symbol(symbol)
            if raw.empty:
                all_issues.append((symbol, None, "数据源没有返回任何K线"))
                continue
            df = raw.copy()
            df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date
            for col in ("volume", "turnover"):
                if col not in df:
                    df[col] = None
            clean, issues = validate_bars(
                symbol, df, allow_non_positive=(adjust == "forward" and market.code == "HK")
            )
            rejected += len(df) - len(clean)
            all_issues.extend(issues)
            if clean.empty:
                continue
            if skip_unchanged:
                before = len(clean)
                clean = self._drop_unchanged(symbol, adjust, clean, table, source=source if reference else None)
                unchanged += before - len(clean)
                if clean.empty:
                    continue
            clean = clean.assign(
                symbol=symbol,
                ts_close_ns=[close_timestamp(d, market).value for d in clean["trade_date"]],
                adjust=adjust,
                source=source,
                batch_id=batch_id,
                ingested_at_ns=ts_ingest,
            )
            dates.extend(clean["trade_date"])
            frames.append(clean[[
                "symbol", "trade_date", "ts_close_ns", *BAR_COLUMNS,
                "adjust", "source", "batch_id", "ingested_at_ns",
            ]])

        written = 0
        self.con.begin()
        try:
            if frames:
                batch = pd.concat(frames, ignore_index=True)
                for col in ("volume", "turnover"):
                    batch[col] = batch[col].astype("float64")
                self.con.register("_batch", batch)
                self.con.execute(f"INSERT INTO {table} SELECT * FROM _batch")
                self.con.unregister("_batch")
                written = len(batch)
            self.con.execute(
                "INSERT INTO ingest_batches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [batch_id, source, adjust, ts_ingest, ",".join(bars), min(dates, default=None),
                 max(dates, default=None), written, rejected,
                 f"[核对] {note or ''}".strip() if reference else note],
            )
            if all_issues:
                self.con.executemany(
                    "INSERT INTO data_issues VALUES (?, ?, ?, ?)",
                    [(batch_id, s, d, i) for s, d, i in all_issues],
                )
            self.con.commit()
        except Exception:
            self.con.rollback()
            raise
        return IngestResult(batch_id, written, rejected, all_issues, unchanged)

    def _drop_unchanged(
        self,
        symbol: str,
        adjust: str,
        df: pd.DataFrame,
        table: str = "daily_bars",
        source: str | None = None,
    ) -> pd.DataFrame:
        latest = self.con.execute(
            f"""
            SELECT trade_date, open, high, low, close, volume, turnover FROM {table}
            WHERE symbol = ? AND adjust = ?
              AND (?::VARCHAR IS NULL OR source = ?)
            QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY ingested_at_ns DESC) = 1
            """,
            [symbol, adjust, source, source],
        ).df()
        if latest.empty:
            return df
        latest["trade_date"] = pd.to_datetime(latest["trade_date"]).dt.date
        merged = df.merge(latest, on="trade_date", how="left", suffixes=("", "_old"), indicator=True)
        same = merged["_merge"] == "both"
        for col in BAR_COLUMNS:
            new = pd.to_numeric(merged[col], errors="coerce").astype("float64")
            old = pd.to_numeric(merged[f"{col}_old"], errors="coerce").astype("float64")
            same &= ((new - old).abs() <= 1e-9) | (new.isna() & old.isna())
        return df.loc[~same.to_numpy()]

    # ------------------------------------------------------------------ 读取

    def load(
        self,
        symbols: list[str],
        *,
        adjust: str = "forward",
        start: date | None = None,
        end: date | None = None,
        as_of: pd.Timestamp | None = None,
        reference: bool = False,
        source: str | None = None,
    ) -> dict[str, pd.DataFrame]:
        """读取日线，每个交易日只取最新版本。

        ``as_of``（UTC 时间）用于复现历史：只使用那个时刻之前入库的数据，
        并且只包含那个时刻之前已经收盘的K线。

        返回 {股票代码: DataFrame}，index 是收盘时刻（UTC），
        列为 open/high/low/close/volume/turnover，按时间升序。
        """
        as_of_ns = as_of.tz_convert("UTC").value if as_of is not None else None
        rows = self.con.execute(
            f"""
            SELECT symbol, trade_date, ts_close_ns, open, high, low, close, volume, turnover
            FROM {_table(reference)}
            WHERE symbol IN (SELECT unnest(?::VARCHAR[]))
              AND adjust = ?
              AND (?::VARCHAR IS NULL OR source = ?)
              AND (?::DATE IS NULL OR trade_date >= ?::DATE)
              AND (?::DATE IS NULL OR trade_date <= ?::DATE)
              AND (?::BIGINT IS NULL OR ingested_at_ns <= ?::BIGINT)
              AND (?::BIGINT IS NULL OR ts_close_ns   <= ?::BIGINT)
            QUALIFY row_number() OVER (
                PARTITION BY symbol, trade_date ORDER BY ingested_at_ns DESC
            ) = 1
            ORDER BY symbol, ts_close_ns
            """,
            [symbols, adjust, source, source, start, start, end, end, as_of_ns, as_of_ns, as_of_ns, as_of_ns],
        ).df()

        out: dict[str, pd.DataFrame] = {}
        for symbol in symbols:
            df = rows[rows["symbol"] == symbol]
            df = df.set_index(pd.to_datetime(df["ts_close_ns"], unit="ns", utc=True))
            df.index.name = "timestamp"
            out[symbol] = df[BAR_COLUMNS].astype("float64")
        return out

    def save_lot_sizes(self, lot_sizes: dict[str, int]) -> None:
        now = pd.Timestamp.now(tz="UTC").value
        self.con.executemany(
            "INSERT OR REPLACE INTO instruments VALUES (?, ?, ?)",
            [(s, int(n), now) for s, n in lot_sizes.items()],
        )

    def lot_sizes(self, symbols: list[str]) -> dict[str, int]:
        rows = self.con.execute(
            "SELECT symbol, lot_size FROM instruments WHERE symbol IN (SELECT unnest(?::VARCHAR[]))",
            [symbols],
        ).fetchall()
        return dict(rows)

    def last_dates(self, symbols: list[str], adjust: str = "none") -> dict[str, date]:
        """主数据表里每只股票最新的交易日。"""
        rows = self.con.execute(
            "SELECT symbol, max(trade_date) FROM daily_bars WHERE symbol IN (SELECT unnest(?::VARCHAR[])) "
            "AND adjust = ? GROUP BY symbol",
            [symbols, adjust],
        ).fetchall()
        return {s: pd.Timestamp(d).date() for s, d in rows}

    def latest_sources(self, symbols: list[str], adjust: str = "none") -> dict[str, str]:
        """每只股票最新一根K线来自哪个数据源（主数据表）。用来发现正在使用备用数据。"""
        rows = self.con.execute(
            """
            SELECT symbol, source FROM daily_bars
            WHERE symbol IN (SELECT unnest(?::VARCHAR[])) AND adjust = ?
            QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY trade_date DESC, ingested_at_ns DESC) = 1
            """,
            [symbols, adjust],
        ).fetchall()
        return dict(rows)

    def coverage(self, reference: bool = False) -> pd.DataFrame:
        """每只股票的数据覆盖范围（最新版本）。"""
        if reference:
            return self.con.execute(
                """
                SELECT source, symbol, adjust, count(DISTINCT trade_date) AS bars,
                       min(trade_date) AS first_date, max(trade_date) AS last_date,
                       count(DISTINCT batch_id) AS batches
                FROM ref_bars GROUP BY source, symbol, adjust ORDER BY source, symbol, adjust
                """
            ).df()
        return self.con.execute(
            """
            SELECT symbol, adjust, count(DISTINCT trade_date) AS bars,
                   min(trade_date) AS first_date, max(trade_date) AS last_date,
                   count(DISTINCT batch_id) AS batches
            FROM daily_bars GROUP BY symbol, adjust ORDER BY symbol, adjust
            """
        ).df()

    def replace_flags(self, symbols: list[str], start: date, end: date,
                      flags: list[tuple[str, date, str, str]], source: str = "xcheck") -> int:
        """用一次核对的结果替换这些股票在 [start, end] 内的可疑数据标记。

        只替换实际核对过的股票和区间：修好了的问题自然消失，没核对到的旧标记保留。
        ``flags`` 为 [(股票, 交易日, 类别, 说明)]。返回写入条数。
        """
        now = pd.Timestamp.now(tz="UTC").value
        self.con.begin()
        try:
            self.con.execute(
                "DELETE FROM data_flags WHERE source = ? AND symbol IN (SELECT unnest(?::VARCHAR[])) "
                "AND trade_date BETWEEN ? AND ?",
                [source, symbols, start, end],
            )
            if flags:
                self.con.executemany(
                    "INSERT INTO data_flags VALUES (?, ?, ?, ?, ?, ?)",
                    [(sym, d, kind, detail, source, now) for sym, d, kind, detail in flags],
                )
            self.con.commit()
        except Exception:
            self.con.rollback()
            raise
        return len(flags)

    def flags(self, symbols: list[str] | None = None, start: date | None = None,
              end: date | None = None) -> pd.DataFrame:
        """可疑数据标记（来自交叉核对），按股票、日期排序。"""
        return self.con.execute(
            """
            SELECT symbol, trade_date, kind, detail, source, flagged_at_ns FROM data_flags
            WHERE (?::VARCHAR[] IS NULL OR symbol IN (SELECT unnest(?::VARCHAR[])))
              AND (?::DATE IS NULL OR trade_date >= ?::DATE)
              AND (?::DATE IS NULL OR trade_date <= ?::DATE)
            ORDER BY symbol, trade_date
            """,
            [symbols, symbols, start, start, end, end],
        ).df()

    def issues(self, batch_id: str | None = None) -> pd.DataFrame:
        return self.con.execute(
            "SELECT * FROM data_issues WHERE ?::VARCHAR IS NULL OR batch_id = ? ORDER BY symbol, trade_date",
            [batch_id, batch_id],
        ).df()

    def ingest_macro(
        self,
        series_map: dict[str, list[tuple[date, float]]],
        *,
        source: str = "fred",
    ) -> tuple[int, int]:
        """只追加写入宏观日度序列（未变化的观测值跳过），返回 ``(写入行数, 跳过行数)``。"""
        now_ns = pd.Timestamp.now(tz="UTC").value
        ids = sorted(series_map)
        if not ids:
            return 0, 0
        existing_rows = self.con.execute(
            """
            SELECT series_id, obs_date, value FROM (
                SELECT series_id, obs_date, value,
                       row_number() OVER (PARTITION BY series_id, obs_date ORDER BY ingested_at_ns DESC) AS rn
                FROM macro_series
                WHERE series_id IN (SELECT unnest(?::VARCHAR[]))
            ) WHERE rn = 1
            """,
            [ids],
        ).fetchall()
        latest: dict[tuple[str, date], float] = {
            (str(sid), d): float(v) for sid, d, v in existing_rows
        }

        to_insert: list[tuple[str, date, float, str, int]] = []
        skipped = 0
        for sid, pairs in series_map.items():
            for d, val in pairs:
                prev = latest.get((sid, d))
                if prev is not None and abs(prev - float(val)) <= 1e-9:
                    skipped += 1
                    continue
                to_insert.append((sid, d, float(val), source, now_ns))

        if to_insert:
            frame = pd.DataFrame(
                to_insert,
                columns=["series_id", "obs_date", "value", "source", "ingested_at_ns"],
            )
            self.con.register("_macro_in", frame)
            try:
                self.con.execute(
                    "INSERT INTO macro_series SELECT series_id, obs_date::DATE, value::DOUBLE, source, ingested_at_ns::BIGINT FROM _macro_in"
                )
            finally:
                self.con.unregister("_macro_in")
        return len(to_insert), skipped

    def load_macro(
        self,
        series_ids: list[str] | tuple[str, ...],
        *,
        start: date | None = None,
        end: date | None = None,
        as_of: pd.Timestamp | None = None,
    ) -> dict[str, list[tuple[date, float]]]:
        """读取指定宏观序列的最新版本（支持 ``as_of`` 时间截断；旧库无表时安全返回空字典）。"""
        ids = [str(s).strip().upper() for s in series_ids if str(s).strip()]
        if not ids:
            return {}
        as_of_ns = int(pd.Timestamp(as_of, tz="UTC").value) if as_of is not None else None
        try:
            rows = self.con.execute(
                """
                SELECT series_id, obs_date, value FROM (
                    SELECT series_id, obs_date, value,
                           row_number() OVER (PARTITION BY series_id, obs_date ORDER BY ingested_at_ns DESC) AS rn
                    FROM macro_series
                    WHERE series_id IN (SELECT unnest(?::VARCHAR[]))
                      AND (?::DATE IS NULL OR obs_date >= ?::DATE)
                      AND (?::DATE IS NULL OR obs_date <= ?::DATE)
                      AND (?::BIGINT IS NULL OR ingested_at_ns <= ?::BIGINT)
                ) WHERE rn = 1
                ORDER BY series_id, obs_date
                """,
                [ids, start, start, end, end, as_of_ns, as_of_ns],
            ).fetchall()
        except duckdb.CatalogException:
            return {}
        out: dict[str, list[tuple[date, float]]] = {sid: [] for sid in ids}
        for sid, d, val in rows:
            out.setdefault(str(sid), []).append((d, float(val)))
        return out
