"""美联储圣路易斯分行（FRED）官方宏观日度数据客户端。

使用系统 ``curl``（支持 HTTP/2 且通过 ``-K -`` 标准输入传递 URL，避免 API Key 出现在进程命令行参数中），
兼容本机网络环境并支持离线注入抓取函数用于单元测试。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from prism_trader.watch.notify import load_env_file

FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"


@dataclass(frozen=True)
class MacroSeriesMeta:
    series_id: str
    name: str
    unit: str
    lag_days: int = 1  # 保守发布滞后天数（避免 T 日收盘时误用次日才公布的官方观测值）


# 面向量化宏观风控的 5 条核心日度官方序列
FRED_MACRO_CATALOG: dict[str, MacroSeriesMeta] = {
    "BAMLH0A0HYM2": MacroSeriesMeta("BAMLH0A0HYM2", "美国高收益债期权调整利差 (HY OAS)", "%", lag_days=1),
    "T10Y2Y": MacroSeriesMeta("T10Y2Y", "美债 10Y-2Y 收益率曲线利差", "%", lag_days=1),
    "T10Y3M": MacroSeriesMeta("T10Y3M", "美债 10Y-3M 收益率曲线利差", "%", lag_days=1),
    "VIXCLS": MacroSeriesMeta("VIXCLS", "CBOE 标普500 恐慌指数 (VIX)", "点", lag_days=1),
    "DGS10": MacroSeriesMeta("DGS10", "美国 10 年期国债收益率", "%", lag_days=1),
}

DEFAULT_FRED_SERIES: tuple[str, ...] = tuple(FRED_MACRO_CATALOG.keys())

Fetcher = Callable[[str], str]


def resolve_fred_api_key(env_file: Path = Path(".env")) -> str:
    load_env_file(env_file)
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "缺少 FRED_API_KEY。请在 https://fred.stlouisfed.org/docs/api/api_key.html 免费申请后，"
            "写入项目根目录 .env 文件的 FRED_API_KEY=... 中。"
        )
    return key


def parse_fred_observations(raw_json: str) -> list[tuple[date, float]]:
    """解析 FRED observations JSON，过滤假期缺失点 ``'.'`` 并按日期升序去重。"""
    payload = json.loads(raw_json)
    if "error_message" in payload:
        raise RuntimeError(f"FRED API 报错：{payload.get('error_code')} {payload['error_message']}")
    obs = payload.get("observations") or []
    by_date: dict[date, float] = {}
    for row in obs:
        val_str = str(row.get("value", "")).strip()
        if not val_str or val_str == ".":
            continue
        try:
            d = date.fromisoformat(str(row["date"])[:10])
            v = float(val_str)
        except (KeyError, ValueError):
            continue
        by_date[d] = v
    return sorted(by_date.items(), key=lambda x: x[0])


def _curl_fetch(url: str, *, timeout: int = 30) -> str:
    curl_bin = shutil.which("curl.exe") or shutil.which("curl")
    if not curl_bin:
        raise RuntimeError("未找到系统 curl 可执行文件，无法通过 HTTP/2 请求 FRED API")
    # 通过 -K - 标准输入传递 URL，避免 api_key 暴露在命令行参数列表里；不覆盖默认 UA 以免触发 FRED 边缘防护超时
    config_input = f'url = "{url}"\n'
    proc = subprocess.run(
        [curl_bin, "-sS", "--fail-with-body", "--max-time", str(timeout), "-K", "-"],
        input=config_input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        # 防止报错文本意外包含密钥
        if "api_key=" in err:
            err = err.split("api_key=")[0] + "api_key=***"
        raise RuntimeError(f"FRED 请求失败（curl exit {proc.returncode}）：{err[:200]}")
    return proc.stdout


class FredSource:
    name = "fred"

    def __init__(self, api_key: str | None = None, *, env_file: Path = Path(".env"), fetcher: Fetcher | None = None) -> None:
        self._api_key = api_key if api_key is not None else resolve_fred_api_key(env_file)
        self._fetcher = fetcher or _curl_fetch

    def fetch_series(self, series_id: str, start: date, end: date | None = None) -> list[tuple[date, float]]:
        params: dict[str, str] = {
            "series_id": series_id.strip().upper(),
            "api_key": self._api_key,
            "file_type": "json",
            "observation_start": start.isoformat(),
        }
        if end is not None:
            params["observation_end"] = end.isoformat()
        url = f"{FRED_API_URL}?{urllib.parse.urlencode(params)}"
        text = self._fetcher(url)
        return parse_fred_observations(text)
