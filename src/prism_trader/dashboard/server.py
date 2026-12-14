"""本地网页看板轻量级 HTTP 服务（仅使用 Python 标准库，无额外依赖）。

只读：看板不会写台账、不会下单、不会从长桥拉数据。
"""

from __future__ import annotations

import json
import threading
import mimetypes
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from prism_trader.dashboard.analytics import load_dashboard_snapshot
from prism_trader.pools import DEFAULT_POOLS_FILE
from prism_trader.watch.config import DEFAULT_WATCH_FILE, DEFAULT_WATCH_STATE
from prism_trader.watch.journal import (
    DEFAULT_WATCH_JOURNAL,
    evaluate_journal_events,
    load_combined_daily_closes,
    load_journal_events,
)
from prism_trader.watch.monitor import load_watch_snapshot

STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES = {"index.html", "styles.css", "app.js", "assets/prism.png"}


class DashboardState:
    def __init__(
        self,
        db_path: Path,
        pools_file: Path,
        pool_name: str,
        *,
        watch_config: Path = DEFAULT_WATCH_FILE,
        watch_state: Path = DEFAULT_WATCH_STATE,
        watch_journal: Path = DEFAULT_WATCH_JOURNAL,
    ) -> None:
        self.db_path = db_path
        self.pools_file = pools_file
        self.pool_name = pool_name
        self.watch_config = watch_config
        self.watch_state = watch_state
        self.watch_journal = watch_journal
        self._snapshot: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def watch_snapshot(self) -> dict[str, Any]:
        return load_watch_snapshot(config_path=self.watch_config, state_path=self.watch_state)

    def watch_review(self) -> dict[str, Any]:
        events = load_journal_events(self.watch_journal)
        syms = sorted({str(e.get("symbol") or "") for e in events if e.get("symbol")})
        closes_path = self.watch_journal.parent / "watch_daily_closes.json"
        prices = load_combined_daily_closes(syms, db_path=self.db_path, closes_path=closes_path) if syms else {}
        return evaluate_journal_events(events, prices)

    def snapshot(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._lock:  # 多个请求同时刷新时只算一次
            if self._snapshot is None or refresh:
                self._snapshot = load_dashboard_snapshot(
                    db_path=self.db_path,
                    pools_file=self.pools_file,
                    pool_name=self.pool_name,
                )
            return self._snapshot


def make_handler(state: DashboardState) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def end_headers(self) -> None:
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # 保持终端输出简洁
            return

        def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            target = (STATIC_DIR / clean).resolve()
            if clean not in STATIC_FILES or not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                return
            content_type, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".css":
                content_type = "text/css; charset=utf-8"
            elif target.suffix == ".js":
                content_type = "application/javascript; charset=utf-8"
            elif target.suffix == ".html":
                content_type = "text/html; charset=utf-8"
            elif target.suffix == ".png":
                content_type = "image/png"
            elif content_type is None:
                content_type = "application/octet-stream"
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            address, port = self.server.server_address[:2]
            if address.startswith("127."):
                allowed = {f"{address}:{port}", f"localhost:{port}"}
                if port == 80:
                    allowed.update({address, "localhost"})
                hosts = self.headers.get_all("Host", [])
                if len(hosts) != 1 or hosts[0].lower() not in allowed:
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
            parsed = urlparse(self.path)
            if parsed.path == "/api/dashboard":
                qs = parse_qs(parsed.query)
                refresh = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                try:
                    self._send_json(state.snapshot(refresh=refresh))
                except Exception:  # noqa: BLE001
                    self._send_json({"error": "无法读取研究快照"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if parsed.path == "/api/watch":
                try:
                    self._send_json(state.watch_snapshot())
                except Exception:  # noqa: BLE001
                    self._send_json({"error": "无法读取盯盘数据"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if parsed.path == "/api/watch/review":
                try:
                    self._send_json(state.watch_review())
                except Exception:  # noqa: BLE001
                    self._send_json({"error": "无法读取事件复盘"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if parsed.path == "/api/health":
                self._send_json({"ok": True})
                return

            self._send_static(parsed.path)

    return DashboardHandler


def run_dashboard_server(
    *,
    db_path: Path = Path("data/market.duckdb"),
    pools_file: Path = DEFAULT_POOLS_FILE,
    pool_name: str = "default",
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
) -> None:
    state = DashboardState(db_path=db_path, pools_file=pools_file, pool_name=pool_name)
    # 预先构建一次快照，启动即校验行情库可读
    snap = state.snapshot(refresh=True)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    url = f"http://{host}:{port}"
    print(f"Prism Trader 本地看板已启动: {url}")
    print(f"行情库: {db_path} | 股票池: {pool_name} ({snap['meta']['symbol_count']} 只) | 最新收盘: {snap['meta']['latest_close']}")
    print("按 Ctrl+C 停止服务。")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n看板服务已停止。")
    finally:
        server.server_close()
