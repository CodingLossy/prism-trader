"""盘中报价质量检查。所有时间为北京时间，价格均按未复权报价比较。"""
import math
from http.client import HTTPException
import re
from datetime import datetime
from urllib.request import urlopen

STAMP = "%Y-%m-%d %H:%M:%S"
TTL = 900


def positive(x):
    return type(x) in (int, float) and 0 < x < math.inf


def parse_tencent(payload, requested):
    rows = {}
    seen = set()
    for line in payload.decode("gbk", errors="replace").splitlines():
        fields = line.split("~")
        if len(fields) < 31 or not re.fullmatch(r"[0-9]{5}", fields[2]):
            continue
        code = fields[2]
        symbol = f"{int(code)}.HK"
        if symbol not in requested or not fields[0].startswith(f'v_hk{code}="'):
            continue
        if symbol in seen:
            rows.pop(symbol, None)
            continue
        seen.add(symbol)
        try:
            stamp = datetime.strptime(fields[30], "%Y/%m/%d %H:%M:%S")
            rows[symbol] = (float(fields[3]), stamp)
        except ValueError:
            continue
    return rows


def references(symbols):
    codes = [f"hk{int(s[:-3]):05d}" for s in symbols if re.fullmatch(r"[0-9]{1,5}\.HK", s)]
    rows = {}
    for start in range(0, len(codes), 50):
        url = "https://qt.gtimg.cn/q=" + ",".join(codes[start:start+50])
        try:
            with urlopen(url, timeout=4) as response:
                rows.update(parse_tencent(response.read(1024 * 1024), symbols))
        except (OSError, ValueError, HTTPException):
            continue
    return rows


def assess(q, now, *, require_reference=False, reference=None):
    """按规则分级，分数只表示检查覆盖和结果，不预测涨跌。"""
    px, prev = q.get("last_price"), q.get("prev_close")
    reasons = []
    age = None
    try:
        stamp = datetime.strptime(q.get("quote_time"), STAMP)
        age = int((now - stamp).total_seconds())
        if age < 0 or age >= TTL:
            reasons.append("未来行情" if age < 0 else "行情过期")
    except (TypeError, ValueError):
        reasons.append("行情时间无效")
    if not positive(px) or not positive(prev):
        reasons.append("现价或昨收无效")
    else:
        if abs(px - prev) > prev * 0.30:
            reasons.append("涨跌超过30%")
        low, high = q.get("low"), q.get("high")
        if ("low" in q or "high" in q) and not (
            positive(low) and positive(high) and low <= px <= high
        ):
            reasons.append("日内区间异常")

    gap = skew = None
    if require_reference:
        if not reference or not positive(reference[0]):
            reasons.append("腾讯报价缺失")
        else:
            other, at = reference
            if age is not None:
                skew = abs(int((stamp - at).total_seconds()))
            if not 0 <= (now - at).total_seconds() < TTL or skew is None or skew > 60:
                reasons.append("两源时间不可比")
            elif positive(px):
                gap = round(abs(px - other) / other * 100, 6)
                if gap > 0.5:
                    reasons.append("两源价差超过0.5%")
    return dict(blocked=bool(reasons), reasons=reasons, age_seconds=age,
                score=0 if reasons else (100 if require_reference else 80),
                reference="tencent" if require_reference else None,
                skew_seconds=skew, gap_pct=gap)
