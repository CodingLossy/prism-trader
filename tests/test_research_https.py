import re
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import uuid4

import pytest

from scripts.research_https import HOST, ROUTES, check, tunnel_config


def test_tunnel_routes():
    uid = str(uuid4())
    config = tunnel_config(HOST, uid)
    assert config.endswith("  - service: http_status:404\n")
    assert "http://127.0.0.1:8877" in config
    assert f"state/{uid}.json" in config
    assert re.fullmatch(ROUTES, "/v1/account/devices/" + uuid4().hex)
    for path in ["/", "/v1/admin/overview", "/v1/pair", "/v1/account/devices/other", "/v1/summary/x"]:
        assert not re.fullmatch(ROUTES, path)
    for bad in ["*", "a.b\nservice: evil", "https://a.b", "a.b:80", "a.b/"]:
        with pytest.raises(ValueError):
            tunnel_config(bad, uid)


def test_https_boundary():
    trustme = pytest.importorskip("trustme")
    ca = trustme.CA()
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("127.0.0.1").configure_cert(server_tls)
    client = ssl.create_default_context()
    ca.configure_trust(client)

    class Handler(BaseHTTPRequestHandler):
        status = 401
        cache = "no-store"

        def do_GET(self):
            assert not self.headers.get("Authorization")
            allowed = re.fullmatch(ROUTES, self.path)
            self.send_response(self.status if allowed else 404)
            self.send_header("Cache-Control", self.cache)
            self.end_headers()
            self.wfile.write(b'{"error":"unauthorized"}')

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.do_GET()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = server_tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            check("127.0.0.1", server.server_port, client)
            with pytest.raises(ssl.SSLCertVerificationError):
                check("127.0.0.1", server.server_port)
            for Handler.status, Handler.cache in [(302, "no-store"), (200, "no-store"), (401, "public")]:
                with pytest.raises(ValueError):
                    check("127.0.0.1", server.server_port, client)
        finally:
            server.shutdown()
            thread.join()
