"""多源实时财经新闻与港交所公告聚合（严格保留来源与原文链接）。

数据源策略：
- **长桥官方公告**（``QuoteContext.filings``）：港交所 / SEC 官方 PDF 公告，权威度最高。
- **东方财富 7x24 快讯** + **华尔街见闻 7x24 电报**：国内直连，秒级盘中突发消息，按个股关键词实时匹配。
- **东方财富个股资讯**：国内直连，按时间排序的中文财经报道，要求标题命中个股关键词防噪音。
- **Google News 中文 RSS**：走系统代理（适配 Clash，可用 ``PRISM_NEWS_PROXY`` 覆盖），覆盖全网中文媒体。
- **Yahoo Finance News**：仅针对美股标的自动补充英文财经报道。
"""

from __future__ import annotations

import email.utils
import hashlib
import json
import logging
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from prism_trader.watch.config import StockPlan

log = logging.getLogger(__name__)

try:
    SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001 - 极简 Linux 容器未装 tzdata 时退回固定 UTC+8
    SHANGHAI = timezone(timedelta(hours=8))
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

Getter = Callable[[str], str]

_TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("业绩/销量", ("业绩", "财报", "营收", "净利", "盈利", "亏损", "销量", "交付", "月度", "季报", "年报", "earnings", "revenue")),
    ("产品/合作", ("发布", "推出", "模型", "智能体", "新品", "车型", "合作", "签约", "中标", "协议", "量产", "出海", "launch", "partnership")),
    ("融资/减持", ("配售", "增发", "折价", "减持", "解禁", "回购", "增持", "募资", "IPO", "发行", "股份变动", "offering", "buyback")),
    ("评级/目标价", ("目标价", "评级", "买入", "跑赢", "大行", "研报", "摩根", "高盛", "花旗", "瑞银", "upgrade", "downgrade")),
    ("监管/风险", ("调查", "处罚", "违规", "诉讼", "制裁", "风险", "警示", "停牌", "欠薪", "问询", "lawsuit", "probe")),
    ("盘中异动", ("大涨", "拉升", "涨超", "飙升", "翻红", "大跌", "跌超", "跳水", "午后", "盘中", "异动", "新高", "新低")),
)

_POS_WORDS = (
    "大涨", "拉升", "涨超", "飙升", "新高", "中标", "签约", "发布", "突破", "扭亏", "预增",
    "翻倍", "创新高", "跻身前三", "回购", "增持", "获批", "利好", "上调目标价", "买入评级",
    "跑赢", "超预期", "量产", "surge", "beat", "upgrade", "record high",
)
_NEG_WORDS = (
    "大跌", "暴跌", "跌超", "跳水", "新低", "减持", "配售", "折价", "亏损", "预亏", "下滑",
    "下调", "调查", "处罚", "违规", "停牌", "解禁", "诉讼", "风险", "欠薪", "不及预期",
    "plunge", "miss", "downgrade", "offering", "lawsuit",
)


@dataclass
class NewsItem:
    id: str
    symbol: str
    source: str
    title: str
    url: str
    published_at: str  # 北京时间 YYYY-MM-DD HH:MM
    published_ts: float
    category: str  # 官方公告 / 7x24快讯 / 财经资讯
    sentiment: str  # 利好 / 利空 / 中性
    tags: list[str] = field(default_factory=list)
    summary: str = ""
    estimated_time: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _normalize_proxy_mode(raw: str | None, *, default: str) -> str:
    if raw is None:
        return default
    val = raw.strip()
    if not val:
        return default
    low = val.lower()
    if low in ("direct", "none", "off", "false", "0"):
        return "direct"
    if low in ("system", "env", "auto", "true", "on", "1"):
        return "system"
    return val


def resolve_news_proxy_modes() -> dict[str, str]:
    """解析国内直连源（东财/华尔街见闻）与海外源（Google/Yahoo）的代理模式。

    优先级：
    - 国内源：``PRISM_DIRECT_NEWS_PROXY`` > ``PRISM_NEWS_ALL_PROXY`` > ``"direct"``
    - 海外源：``PRISM_NEWS_PROXY`` > ``PRISM_NEWS_ALL_PROXY`` > ``"system"``
    云端虚拟机（如 Muse）如需全部走容器代理，只需设置 ``PRISM_NEWS_ALL_PROXY=system`` 或代理地址。
    """
    all_raw = os.environ.get("PRISM_NEWS_ALL_PROXY")
    all_mode = _normalize_proxy_mode(all_raw, default="") if (all_raw is not None and all_raw.strip()) else None

    dom_raw = os.environ.get("PRISM_DIRECT_NEWS_PROXY")
    if dom_raw is not None and dom_raw.strip():
        domestic = _normalize_proxy_mode(dom_raw, default="direct")
    elif all_mode is not None:
        domestic = all_mode
    else:
        domestic = "direct"

    ov_raw = os.environ.get("PRISM_NEWS_PROXY")
    if ov_raw is not None and ov_raw.strip():
        overseas = _normalize_proxy_mode(ov_raw, default="system")
    elif ov_raw is not None:
        # 显式设为空字符串沿用旧行为：直连
        overseas = "direct"
    elif all_mode is not None:
        overseas = all_mode
    else:
        overseas = "system"

    return {"domestic": domestic, "overseas": overseas}


def _build_opener(mode: str) -> urllib.request.OpenerDirector:
    if mode == "direct":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if mode == "system":
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": mode, "https": mode}))


def _direct_get(url: str, *, referer: str | None = None) -> str:
    opener = _build_opener(resolve_news_proxy_modes()["domestic"])
    headers = {"User-Agent": _UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=12) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _proxy_get(url: str) -> str:
    opener = _build_opener(resolve_news_proxy_modes()["overseas"])
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with opener.open(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


_MEDIA_SUFFIX_RE = re.compile(
    r"(?:_[^_]{1,16}|(?:\s+[-—–|｜]\s*|-\s*)(?:[^-—–|｜]{1,24}))$"
)
_MEDIA_HINT_RE = re.compile(
    r"(?:\.cn|\.com|网|财经|直播|市场|频道|资讯|快讯|日报|时报|新闻|证券|股吧|社区|专栏|视点|观察|"
    r"tradingview|finance|news|reuters|bloomberg|benzinga|moomoo|yahoo)",
    re.IGNORECASE,
)


def _clean_headline(title: str) -> str:
    """剥离财经转载标题末尾的媒体/频道后缀（如 `_股市直播_市场`、`- CFi.CN 中财网`），仅用于去重比较。"""
    s = (title or "").strip()
    for _ in range(3):
        m = _MEDIA_SUFFIX_RE.search(s)
        if not m:
            break
        suffix = m.group(0)
        prefix = s[: m.start()].strip()
        if len(re.sub(r"[\s\W_]+", "", prefix)) < 8:
            break
        # `_后缀` 常见于站点栏目拼接；`- / |` 后缀要求包含明显媒体/频道特征，避免误伤正文
        if suffix.startswith("_") or _MEDIA_HINT_RE.search(suffix):
            s = prefix
        else:
            break
    return s


def _norm_title(title: str) -> str:
    s = re.sub(r"[\s\W_]+", "", _clean_headline(title).lower())
    return s[:40]


def news_fingerprint(symbol: str, title: str) -> str:
    return f"{symbol.upper()}|{_norm_title(title)}"


def titles_similar(norm_a: str, norm_b: str) -> bool:
    """判定两篇同标的归一化标题是否为同一条新闻的跨来源转载。"""
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    shorter = min(len(norm_a), len(norm_b))
    if shorter >= 10 and (norm_a in norm_b or norm_b in norm_a):
        return True
    if shorter >= 10:
        bg_a = {norm_a[i:i + 2] for i in range(len(norm_a) - 1)}
        bg_b = {norm_b[i:i + 2] for i in range(len(norm_b) - 1)}
        union = len(bg_a | bg_b)
        if union > 0 and (len(bg_a & bg_b) / union) >= 0.65:
            return True
    return False


def _make_id(symbol: str, title: str, url: str) -> str:
    key = f"{symbol}|{_norm_title(title) or url}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _fmt_ts(dt: datetime) -> tuple[str, float]:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SHANGHAI)
    sh = dt.astimezone(SHANGHAI)
    return sh.strftime("%Y-%m-%d %H:%M"), sh.timestamp()


def _matches_keywords(text: str, keywords: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(kw.lower() in low for kw in keywords if kw)


_MARKET_ROUNDUP_MARKERS = (
    "三大指数", "收盘播报", "早盘播报", "午盘播报", "盘前必读", "收评", "午评",
    "早报", "晚报", "涨跌停复盘", "资金流向一览", "市场综述", "今日要闻", "盘面回顾",
)


def _matches_stock_news(title: str, body: str, keywords: tuple[str, ...]) -> bool:
    """7x24 快讯相关性判定：优先标题命中，拦截大盘综合收评通稿，避免正文顺带提及造成误报。"""
    if _matches_keywords(title, keywords):
        return True
    head_blob = f"{title} {body[:120]}"
    if any(m in head_blob for m in _MARKET_ROUNDUP_MARKERS):
        return False
    return _matches_keywords(body[:80], keywords)


def classify_news(title: str, summary: str = "", *, is_filing: bool = False) -> tuple[str, list[str]]:
    """根据透明关键词规则判断事件标签与情绪方向（不做黑箱预测）。"""
    blob = f"{title} {summary}"
    low = blob.lower()
    tags: list[str] = ["官方公告"] if is_filing else []
    for tag, words in _TAG_RULES:
        if any(w.lower() in low for w in words):
            tags.append(tag)

    pos = sum(1 for w in _POS_WORDS if w.lower() in low)
    neg = sum(1 for w in _NEG_WORDS if w.lower() in low)
    if neg > pos:
        sentiment = "利空"
    elif pos > neg:
        sentiment = "利好"
    else:
        sentiment = "中性"
    return sentiment, tags[:4]


# ------------------------------------------------------------------ 1. 长桥官方公告


def filing_id(symbol: str, title: str, url: str, published: str) -> str:
    """同一 SEC 申报可能有多个附件。其他公告优先使用完整文档地址。"""
    parts = urllib.parse.urlsplit(url)
    accession = re.search(r"/edgar/data/\d+/(\d{18})(?:/|$)", parts.path, re.I)
    if accession:
        key = "sec:" + accession[1]
    elif parts.netloc and parts.path:
        key = parts.netloc.lower() + parts.path + ("?" + parts.query if parts.query else "")
    else:
        key = published + "|" + title
    return hashlib.sha256(f"{symbol}|filing|{key}".encode()).hexdigest()[:24]


def _prefer_chinese(items: list[NewsItem]) -> list[NewsItem]:
    # 仅对同一分钟内类型明确且中英各一份的港股公告配对。
    groups = {}
    for item in items:
        for i, (en, zh) in enumerate((
            ("next day disclosure return", "翌日披露报表"),
            ("monthly return of equity issuer", "股份发行人证券变动月报表"),
            ("announcement of the results for the", "业绩公布"),
        )):
            title = item.title.lower().replace("的", "")
            if title.startswith("截至") and title.endswith(zh):
                title = zh
            if title.startswith(en) or title.startswith(zh):
                pair = groups.setdefault((item.published_at[:16], i), ([], []))
                pair[int(title.startswith(zh))].append(item.id)
    drop = {en[0] for en, zh in groups.values() if len(en) == len(zh) == 1}
    return [item for item in items if item.id not in drop]


def fetch_longbridge_filings(ctx, plan: StockPlan, *, limit: int = 6) -> list[NewsItem]:
    """拉取港交所 / SEC 官方公告（优先保留中文公告标题与原文 PDF 链接）。"""
    try:
        raw_items = ctx.filings(plan.symbol) or []
    except Exception as exc:  # noqa: BLE001
        log.warning("长桥公告拉取失败 %s: %s", plan.symbol, exc)
        return []

    out: list[NewsItem] = []
    seen_ids: set[str] = set()
    for f in raw_items:
        file_name = str(getattr(f, "file_name", "") or "").strip()
        title_attr = str(getattr(f, "title", "") or "").strip()
        title = file_name or title_attr
        if not title:
            continue
        urls = list(getattr(f, "file_urls", None) or [])
        url = str(urls[0]) if urls else ""
        pub = getattr(f, "published_at", None)
        if isinstance(pub, datetime):
            if pub.tzinfo is None:
                # 长桥 SDK 返回 naive 本地时间，按系统当前时区转北京时间
                pub = pub.astimezone(SHANGHAI)
            pub_str, pub_ts = _fmt_ts(pub)
        else:
            continue  # 未知时间不能冒充刚发布

        identity = filing_id(plan.symbol, title, url, pub.isoformat())
        if identity in seen_ids:
            continue
        seen_ids.add(identity)

        sentiment, tags = classify_news(title, is_filing=True)
        out.append(NewsItem(
            id=identity,
            symbol=plan.symbol,
            source="港交所公告" if plan.market == "HK" else "官方公告",
            title=title,
            url=url,
            published_at=pub_str,
            published_ts=pub_ts,
            category="官方公告",
            sentiment=sentiment,
            tags=tags,
            summary=str(getattr(f, "description", "") or "").strip(),
        ))
    if plan.market == "HK":
        out = _prefer_chinese(out)
    return out[:limit]


# ------------------------------------------------------------------ 2. 7x24 突发快讯（东方财富 + 华尔街见闻）


def parse_eastmoney_724(text: str, plans: tuple[StockPlan, ...]) -> list[NewsItem]:
    payload = json.loads(text)
    items = (payload.get("data") or {}).get("fastNewsList") or []
    out: list[NewsItem] = []
    for x in items:
        title = _strip_html(str(x.get("title") or ""))
        digest = _strip_html(str(x.get("digest") or ""))
        if not title and not digest:
            continue
        blob = f"{title} {digest}"
        show_time = str(x.get("showTime") or "")
        try:
            dt = datetime.strptime(show_time[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SHANGHAI)
        except ValueError:
            dt = None
        pub_str, pub_ts = _fmt_ts(dt or datetime.now(SHANGHAI))
        code = str(x.get("code") or "")
        url = f"https://finance.eastmoney.com/a/{code}.html" if code else "https://kuaixun.eastmoney.com/"
        for plan in plans:
            if not _matches_stock_news(title, digest, plan.match_keywords):
                continue
            sentiment, tags = classify_news(title or digest[:40], digest)
            out.append(NewsItem(
                id=_make_id(plan.symbol, title or digest[:50], url),
                symbol=plan.symbol,
                source="东方财富7x24",
                title=title or digest[:80],
                url=url,
                published_at=pub_str,
                published_ts=pub_ts, estimated_time=dt is None,
                category="7x24快讯",
                sentiment=sentiment,
                tags=tags,
                summary=digest[:180] if digest != title else "",
            ))
    return out


def fetch_eastmoney_724(plans: tuple[StockPlan, ...], *, get: Getter | None = None) -> list[NewsItem]:
    url = (
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
        "?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize=50&req_trace=1"
    )
    try:
        text = (get or _direct_get)(url)
        return parse_eastmoney_724(text, plans)
    except Exception as exc:  # noqa: BLE001
        log.warning("东方财富 7x24 快讯拉取失败: %s", exc)
        return []


def parse_wscn_724(text: str, plans: tuple[StockPlan, ...]) -> list[NewsItem]:
    payload = json.loads(text)
    items = (payload.get("data") or {}).get("items") or []
    out: list[NewsItem] = []
    for x in items:
        content = _strip_html(str(x.get("content_text") or x.get("content") or ""))
        title = _strip_html(str(x.get("title") or "")) or content[:80]
        if not title:
            continue
        ts = x.get("display_time")
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(SHANGHAI) if ts else None
        pub_str, pub_ts = _fmt_ts(dt or datetime.now(SHANGHAI))
        url = str(x.get("uri") or "https://wallstreetcn.com/live/global")
        for plan in plans:
            if not _matches_stock_news(title, content, plan.match_keywords):
                continue
            sentiment, tags = classify_news(title, content)
            out.append(NewsItem(
                id=_make_id(plan.symbol, title, url),
                symbol=plan.symbol,
                source="华尔街见闻7x24",
                title=title,
                url=url,
                published_at=pub_str,
                published_ts=pub_ts, estimated_time=dt is None,
                category="7x24快讯",
                sentiment=sentiment,
                tags=tags,
                summary=content[:180] if content != title else "",
            ))
    return out


def fetch_wscn_724(plans: tuple[StockPlan, ...], *, get: Getter | None = None) -> list[NewsItem]:
    url = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=50"
    try:
        text = (get or _direct_get)(url)
        return parse_wscn_724(text, plans)
    except Exception as exc:  # noqa: BLE001
        log.warning("华尔街见闻 7x24 快讯拉取失败: %s", exc)
        return []


# ------------------------------------------------------------------ 3. 东方财富个股资讯


def parse_eastmoney_search(text: str, plan: StockPlan) -> list[NewsItem]:
    lo, hi = text.find("{"), text.rfind("}")
    if lo < 0 or hi <= lo:
        return []
    payload = json.loads(text[lo:hi + 1])
    arts = (payload.get("result") or {}).get("cmsArticleWebOld") or []
    out: list[NewsItem] = []
    for a in arts:
        title = _strip_html(str(a.get("title") or ""))
        if not title or not _matches_keywords(title, plan.match_keywords):
            continue
        date_str = str(a.get("date") or "")
        try:
            dt = datetime.strptime(date_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=SHANGHAI)
        except ValueError:
            dt = None
        pub_str, pub_ts = _fmt_ts(dt or datetime.now(SHANGHAI))
        url = str(a.get("url") or "")
        media = str(a.get("mediaName") or "东方财富")
        content = _strip_html(str(a.get("content") or ""))
        sentiment, tags = classify_news(title, content)
        out.append(NewsItem(
            id=_make_id(plan.symbol, title, url),
            symbol=plan.symbol,
            source=f"东财·{media}" if media and media != "东方财富" else "东方财富",
            title=title,
            url=url,
            published_at=pub_str,
            published_ts=pub_ts, estimated_time=dt is None,
            category="财经资讯",
            sentiment=sentiment,
            tags=tags,
            summary=content[:140],
        ))
    return out


def fetch_eastmoney_search(plan: StockPlan, *, limit: int = 8, get: Getter | None = None) -> list[NewsItem]:
    out: list[NewsItem] = []
    kw = plan.search_keywords[0]
    param = json.dumps({
        "uid": "",
        "keyword": kw,
        "type": ["cmsArticleWebOld"],
        "client": "web",
        "clientType": "web",
        "clientVersion": "curr",
        "param": {
            "cmsArticleWebOld": {
                "searchScope": "default",
                "sort": "time",
                "pageIndex": 1,
                "pageSize": limit,
                "preTag": "",
                "postTag": "",
            }
        },
    }, ensure_ascii=False)
    url = f"https://search-api-web.eastmoney.com/search/jsonp?cb=j&param={urllib.parse.quote(param)}"
    try:
        text = get(url) if get else _direct_get(url, referer="https://so.eastmoney.com/")
        out.extend(parse_eastmoney_search(text, plan))
    except Exception as exc:  # noqa: BLE001
        log.warning("东方财富资讯搜索失败 %s: %s", plan.symbol, exc)
    return out


# ------------------------------------------------------------------ 4. Google News RSS + Yahoo News（美股补充）


def parse_google_news_rss(xml_text: str, plan: StockPlan, *, limit: int = 10) -> list[NewsItem]:
    root = ET.fromstring(xml_text)
    out: list[NewsItem] = []
    for item in root.findall(".//item"):
        raw_title = (item.findtext("title") or "").strip()
        if not raw_title:
            continue
        source_el = item.find("source")
        publisher = (source_el.text or "").strip() if source_el is not None else ""
        title = raw_title
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -(len(publisher) + 3)].strip()
        if not _matches_keywords(title, plan.match_keywords):
            continue
        link = (item.findtext("link") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()
        try:
            dt = email.utils.parsedate_to_datetime(pub_raw).astimezone(SHANGHAI)
        except Exception:  # noqa: BLE001
            dt = None
        pub_str, pub_ts = _fmt_ts(dt or datetime.now(SHANGHAI))
        sentiment, tags = classify_news(title)
        out.append(NewsItem(
            id=_make_id(plan.symbol, title, link),
            symbol=plan.symbol,
            source=publisher or "Google News",
            title=title,
            url=link,
            published_at=pub_str,
            published_ts=pub_ts, estimated_time=dt is None,
            category="财经资讯",
            sentiment=sentiment,
            tags=tags,
        ))
        if len(out) >= limit:
            break
    return out


def fetch_google_news(plan: StockPlan, *, limit: int = 10, get: Getter | None = None) -> list[NewsItem]:
    out: list[NewsItem] = []
    for kw in plan.search_keywords[:2]:
        url = (
            f"https://news.google.com/rss/search?q={urllib.parse.quote(kw)}"
            "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
        )
        try:
            xml_text = (get or _proxy_get)(url)
            out.extend(parse_google_news_rss(xml_text, plan, limit=limit))
        except Exception as exc:  # noqa: BLE001
            log.warning("Google News 拉取失败 %s (%s): %s", plan.symbol, kw, exc)
    return out


def fetch_yahoo_news(plan: StockPlan, *, limit: int = 8, get: Getter | None = None) -> list[NewsItem]:
    if plan.market != "US":
        return []
    code = plan.symbol.split(".")[0].upper().replace(".", "-")
    url = f"https://query1.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(code)}&newsCount={limit}"
    try:
        payload = json.loads((get or _proxy_get)(url))
    except Exception as exc:  # noqa: BLE001
        log.warning("Yahoo News 拉取失败 %s: %s", plan.symbol, exc)
        return []
    out: list[NewsItem] = []
    for n in payload.get("news") or []:
        title = str(n.get("title") or "").strip()
        if not title or not _matches_keywords(title, plan.match_keywords):
            continue
        ts = n.get("providerPublishTime")
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(SHANGHAI) if ts else None
        pub_str, pub_ts = _fmt_ts(dt or datetime.now(SHANGHAI))
        url_link = str(n.get("link") or "")
        sentiment, tags = classify_news(title)
        out.append(NewsItem(
            id=_make_id(plan.symbol, title, url_link),
            symbol=plan.symbol,
            source=str(n.get("publisher") or "Yahoo Finance"),
            title=title,
            url=url_link,
            published_at=pub_str,
            published_ts=pub_ts, estimated_time=dt is None,
            category="财经资讯",
            sentiment=sentiment,
            tags=tags,
        ))
    return out


# ------------------------------------------------------------------ 聚合与去重


def deduplicate_news_items(
    items: list[NewsItem],
    *,
    cutoff_ts: float,
    max_per_symbol: int = 15,
) -> list[NewsItem]:
    """对单只标的的新闻列表按时间倒序去重（含跨来源媒体后缀剥离与 24 小时近似标题去重）。"""
    ordered = sorted(items, key=lambda x: x.published_ts, reverse=True)
    deduped: list[NewsItem] = []
    kept_norms: list[tuple[str, float, str]] = []
    filings_kept = 0
    for it in ordered:
        key = _norm_title(it.title)
        if it.category == "官方公告":
            if any(old.id == it.id for old in deduped):
                continue
        else:
            if any(
                abs(it.published_ts - ts) <= 86_400 and titles_similar(key, prev_key)
                for prev_key, ts, _ in kept_norms
            ):
                continue
        # 保留窗口内的新闻；官方公告额外保底保留最近 2 条，避免公告栏空白
        if it.published_ts < cutoff_ts:
            if it.category == "官方公告" and filings_kept < 2:
                filings_kept += 1
            else:
                continue
        elif it.category == "官方公告":
            filings_kept += 1
        kept_norms.append((key, it.published_ts, it.category))
        deduped.append(it)
        if len(deduped) >= max_per_symbol:
            break
    return deduped


def collect_news(
    plans: tuple[StockPlan, ...],
    *,
    ctx=None,
    lookback_hours: int = 72,
    max_per_symbol: int = 15,
    now: datetime | None = None,
    observe=None,
) -> dict[str, list[NewsItem]]:
    """聚合所有渠道的新闻与公告，按股票归类、去重并按发布时间倒序排列。"""
    now_dt = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    cutoff_ts = (now_dt - timedelta(hours=lookback_hours)).timestamp()

    raw_by_sym: dict[str, list[NewsItem]] = {p.symbol: [] for p in plans}

    def receive(channel, items, symbols):
        if observe is not None:
            observe(channel, items, symbols)
        for item in items:
            raw_by_sym[item.symbol].append(item)

    symbols = tuple(raw_by_sym)
    receive("eastmoney_724", fetch_eastmoney_724(plans), symbols)
    receive("wscn_724", fetch_wscn_724(plans), symbols)
    for plan in plans:
        one = (plan.symbol,)
        if ctx is not None:
            receive("longbridge", fetch_longbridge_filings(ctx, plan, limit=6), one)
        receive("eastmoney_search", fetch_eastmoney_search(plan, limit=8), one)
        receive("google_news", fetch_google_news(plan, limit=10), one)
        if plan.market == "US":
            receive("yahoo", fetch_yahoo_news(plan, limit=6), one)

    return {
        plan.symbol: deduplicate_news_items(
            raw_by_sym[plan.symbol], cutoff_ts=cutoff_ts, max_per_symbol=max_per_symbol,
        )
        for plan in plans
    }
