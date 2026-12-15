#!/usr/bin/env bash
set -euo pipefail
url=$1
for page in index.html en.html demo.html; do
  html=$(curl --retry 5 --retry-connrefused -fsS "$url$page")
  grep -q "connect-src 'none'" <<< "$html"
  if [[ "$page" != demo.html ]]; then
    grep -q 'href="demo.html"' <<< "$html"
    grep -q 'issues/new?' <<< "$html"
    grep -q 'id="plans"' <<< "$html"
  fi
done
curl -fsS -o /dev/null "${url}site.css"
dom=$(mktemp)
trap 'rm -f "$dom"' EXIT
google-chrome --headless --disable-gpu --window-size=390,844 --virtual-time-budget=2500 \
  --dump-dom "${url}demo.html" > "$dom"
grep -q '虚构演示' "$dom"
grep -q 'ORBIT.US' "$dom"
grep -q '记录判断' "$dom"
grep -q '雷达' "$dom"
for label in 首页 发现 持仓 'AI 助手' 我的 每日简报 快照风险; do
  grep -Fq "$label" "$dom"
done
if grep -qE '访问令牌|私人服务|演示 · 连接' "$dom"; then
  echo 'Unexpected private UI in web demo' >&2
  exit 1
fi
