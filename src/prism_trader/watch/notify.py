"""微信推送模块：同时支持企业微信群机器人、Server酱、PushPlus 三种零成本通道。

在项目根目录的 ``.env`` 中任选一种（或多种）配置即可生效：
- ``PRISM_WECOM_WEBHOOK``：企业微信群机器人 Webhook 地址（推荐，免费无限条，绑定微信插件即可在个人微信直接收消息）
- ``PRISM_SERVERCHAN_KEY``：Server酱 SendKey（``SCT...`` 或 ``sctp...``，直推微信服务通知）
- ``PRISM_PUSHPLUS_TOKEN``：PushPlus 令牌（直推个人微信）

国内推送接口默认直连，不走系统代理（避免 Clash 转发异常）。
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Poster = Callable[[str, bytes, dict[str, str]], str]


@dataclass(frozen=True)
class NotifyResult:
    channel: str
    ok: bool
    detail: str


def load_env_file(path: Path = Path(".env")) -> None:
    """轻量读取 .env 到环境变量（不覆盖已设置的环境变量）。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _direct_post(url: str, data: bytes, headers: dict[str, str]) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with opener.open(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def configured_channels() -> list[str]:
    load_env_file()
    out = []
    if os.environ.get("PRISM_WECOM_WEBHOOK", "").strip():
        out.append("wecom")
    if os.environ.get("PRISM_SERVERCHAN_KEY", "").strip():
        out.append("serverchan")
    if os.environ.get("PRISM_PUSHPLUS_TOKEN", "").strip():
        out.append("pushplus")
    return out


def _send_wecom(webhook: str, title: str, markdown: str, post: Poster) -> NotifyResult:
    # 企业微信 markdown 长度上限 4096 字节，截断防超限
    content = f"### {title}\n{markdown}"
    encoded = content.encode("utf-8")
    if len(encoded) > 3900:
        content = encoded[:3880].decode("utf-8", errors="ignore") + "\n..."
    body = json.dumps({"msgtype": "markdown", "markdown": {"content": content}}, ensure_ascii=False).encode("utf-8")
    resp = post(webhook, body, {"Content-Type": "application/json; charset=utf-8"})
    try:
        data = json.loads(resp)
        ok = data.get("errcode") == 0
        return NotifyResult("wecom", ok, "ok" if ok else f"errcode={data.get('errcode')} {data.get('errmsg')}")
    except json.JSONDecodeError:
        return NotifyResult("wecom", False, f"非 JSON 返回: {resp[:120]}")


def _send_serverchan(key: str, title: str, markdown: str, post: Poster) -> NotifyResult:
    m = re.match(r"^sctp(\d+)t", key, re.IGNORECASE)
    url = f"https://{m.group(1)}.push.ft07.com/send/{key}.send" if m else f"https://sctapi.ftqq.com/{key}.send"
    body = urllib.parse.urlencode({"title": title[:32], "desp": markdown}).encode("utf-8")
    resp = post(url, body, {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
    try:
        data = json.loads(resp)
        ok = data.get("code") == 0
        return NotifyResult("serverchan", ok, "ok" if ok else f"code={data.get('code')} {data.get('message')}")
    except json.JSONDecodeError:
        return NotifyResult("serverchan", False, f"非 JSON 返回: {resp[:120]}")


def _send_pushplus(token: str, title: str, markdown: str, post: Poster) -> NotifyResult:
    url = "https://www.pushplus.plus/send"
    body = json.dumps(
        {"token": token, "title": title[:60], "content": markdown, "template": "markdown"},
        ensure_ascii=False,
    ).encode("utf-8")
    resp = post(url, body, {"Content-Type": "application/json; charset=utf-8"})
    try:
        data = json.loads(resp)
        ok = data.get("code") == 200
        return NotifyResult("pushplus", ok, "ok" if ok else f"code={data.get('code')} {data.get('msg')}")
    except json.JSONDecodeError:
        return NotifyResult("pushplus", False, f"非 JSON 返回: {resp[:120]}")


def send_wechat(title: str, markdown: str, *, post: Poster | None = None,
                channels: set[str] | None = None) -> list[NotifyResult]:
    """向选定的已配置渠道发送消息。省略 channels 时使用所有已配置渠道。"""
    load_env_file()
    fn = post or _direct_post
    results: list[NotifyResult] = []

    wecom = os.environ.get("PRISM_WECOM_WEBHOOK", "").strip()
    if wecom and (channels is None or "wecom" in channels):
        try:
            results.append(_send_wecom(wecom, title, markdown, fn))
        except Exception as exc:  # noqa: BLE001
            results.append(NotifyResult("wecom", False, f"{type(exc).__name__}: {exc}"))

    sc_key = os.environ.get("PRISM_SERVERCHAN_KEY", "").strip()
    if sc_key and (channels is None or "serverchan" in channels):
        try:
            results.append(_send_serverchan(sc_key, title, markdown, fn))
        except Exception as exc:  # noqa: BLE001
            results.append(NotifyResult("serverchan", False, f"{type(exc).__name__}: {exc}"))

    pp_token = os.environ.get("PRISM_PUSHPLUS_TOKEN", "").strip()
    if pp_token and (channels is None or "pushplus" in channels):
        try:
            results.append(_send_pushplus(pp_token, title, markdown, fn))
        except Exception as exc:  # noqa: BLE001
            results.append(NotifyResult("pushplus", False, f"{type(exc).__name__}: {exc}"))

    return results


def format_alerts_markdown(alerts: list[dict[str, Any]], stocks: list[dict[str, Any]], scan_at: str) -> tuple[str, str]:
    """把本轮触发的新提醒整理成适合手机微信阅读的 Markdown。"""
    by_sym = {s["symbol"]: s for s in stocks}
    syms = list(dict.fromkeys(a["symbol"] for a in alerts))
    title = f"短线盯盘提醒：{' / '.join(syms)}（{len(alerts)} 条）"

    lines = [f"时间：{scan_at}", ""]
    for a in alerts:
        sym = a["symbol"]
        st = by_sym.get(sym, {})
        name = st.get("name", sym)
        px = st.get("last_price")
        chg = st.get("chg_pct")
        px_txt = f"{px:.2f}（{chg:+.2f}%）" if (px is not None and chg is not None) else ""
        lines.append(f"- **[{a['level']}] {sym} {name}** {px_txt}")
        lines.append(f"  {a['message']}")
        if a.get("url"):
            lines.append(f"  [查看原文]({a['url']})")
    lines.append("")
    lines.append("可在本地看板查看完整计划价位与新闻流，人工确认后再下单。")
    return title, "\n".join(lines)
