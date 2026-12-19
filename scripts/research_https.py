"""Render a local tunnel configuration or check a private mobile endpoint without credentials."""
import argparse
import http.client
import json
import re
import ssl
from uuid import UUID

HOST = "research.lossy.top"
ROUTES = r"^/v1/(summary|health|account/(pair|devices(/[0-9a-f]{32})?))$"


def hostname(value):
    if (not 1 < len(value) <= 253 or "." not in value
            or not all(re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", part)
                       for part in value.split("."))):
        raise ValueError("expected a lowercase hostname without a port or path")
    return value


def tunnel_config(host, tunnel):
    uid = UUID(tunnel)
    return f"""tunnel: {uid}
credentials-file: /home/container/prism/state/{uid}.json
ingress:
  - hostname: {hostname(host)}
    path: '{ROUTES}'
    service: http://127.0.0.1:8877
  - service: http_status:404
"""


def check(host, port=443, context=None):
    for method, path, expected in (
        ("GET", "/", 404),
        ("GET", "/v1/summary", 401),
        ("GET", "/v1/health", 401),
        ("GET", "/v1/account/devices", 401),
        ("POST", "/v1/account/pair", 401),
        ("GET", "/v1/admin/overview", 404),
    ):
        conn = http.client.HTTPSConnection(hostname(host), port, timeout=10, context=context)
        try:
            body = b'{"device":"connection-check"}' if method == "POST" else None
            conn.request(method, path, body, {"Content-Type": "application/json"} if body else {})
            response = conn.getresponse()
            if response.status != expected:
                raise ValueError(f"{method} {path} expected {expected}, got {response.status}")
            if expected == 401:
                cache = response.getheader("Cache-Control", "").lower().split(",")
                if ("no-store" not in [item.strip() for item in cache]
                        or response.getheader("CF-Cache-Status", "").upper() == "HIT"
                        or response.getheader("Age") is not None
                        or json.loads(response.read(512)) != {"error": "unauthorized"}):
                    raise ValueError(f"{path} unexpected authentication or cache response")
        finally:
            conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=HOST)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--config", metavar="TUNNEL_UUID")
    actions.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        check(args.host, context=ssl.create_default_context())
        print("HTTPS and unauthenticated route checks passed")
    else:
        print(tunnel_config(args.host, args.config), end="")
