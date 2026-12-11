"""Serve only the bundled, read-only Vibe 0.1.20 Alpha Zoo on loopback.

The native React page receives the same list and detail schemas as the upstream
server. We never import the upstream API server, providers, trading adapters,
scheduler, or strategy runtime. HTTP requests cannot select files or modules.
"""
from __future__ import annotations

import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import sys
import sysconfig
import threading
from urllib.parse import parse_qs, urlsplit


_STYLE = """
<style>
#winter-mode{margin:0;padding:.6rem 1rem;background:#143548;color:#fff;
 font:500 .875rem/1.45 system-ui,sans-serif}
#root .h-screen{height:calc(100dvh - 2.75rem)}
#root aside, #main>details, #root a[href^="/alpha-zoo/bench"],
#root a[href^="/alpha-zoo/compare"], #main button:has(svg.lucide-play),
#main :is(td,th):has(input[type=checkbox]), #main table:has(input[type=checkbox]) th:first-child
{display:none!important}
</style>
"""
_BANNER = ('<header id="winter-mode">Winter · Vibe-Trading · Alpha Zoo'
           '　唯讀因子目錄 / Read-only catalog · '
           '請返回 Winter 進行 ETF 排名與回測 / Run ETF tests in Winter</header>')
_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
           "font-src 'self'; img-src 'self' data:; connect-src 'self'; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'")
_FACTOR_ID = re.compile(r"[a-z][a-z0-9]+_[a-z0-9_]{1,64}")


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def make_handler(frontend, registry, marker):
    root = frontend.resolve(strict=True)
    html = (root / "index.html").read_text(encoding="utf-8").replace(
        "</head>", _STYLE + "</head>").replace('<div id="root">', _BANNER + '<div id="root">').encode()
    assets = {}
    for path in (*root.joinpath("assets").glob("*"), *root.joinpath("fonts").glob("*"),
                 root / "theme-boot.js", root / "favicon.svg", root / "logo.svg"):
        if (path.suffix in {".css", ".js", ".svg", ".ttf", ".woff", ".woff2"}
                and path.is_file() and path.resolve().is_relative_to(root)):
            assets["/" + path.relative_to(root).as_posix()] = path.resolve()
    catalog = {}
    rows = []
    for aid in registry.list():
        if not _FACTOR_ID.fullmatch(aid):
            raise RuntimeError("Unexpected bundled factor identifier")
        a = registry.get(aid)
        catalog[aid] = a
        row = {k: a.meta.get(k) for k in ("nickname", "theme", "universe", "decay_horizon",
                                         "min_warmup_bars", "requires_sector")}
        rows.append(dict(id=aid, zoo=a.zoo, **row))

    class Reader(BaseHTTPRequestHandler):
        server_version = "WinterReadOnly"
        sys_version = ""

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *_args):
            pass  # No user-provided query strings or browser data in the service log.

        def reply(self, code, payload=b"", mime="text/plain; charset=utf-8", **headers):
            self.send_response(code)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", mime)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _POLICY)
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD" and payload:
                self.wfile.write(payload)

        def do_GET(self):
            addr = f"127.0.0.1:{self.server.server_port}"
            if (self.headers.get_all("Host") != [addr]
                    or self.headers.get("Origin") not in (None, "http://" + addr)):
                return self.reply(403)
            try:
                parsed = urlsplit(self.path)
                params = parse_qs(parsed.query, max_num_fields=8)
            except ValueError:
                return self.reply(400)
            path = parsed.path
            if not path.startswith("/") or parsed.netloc or parsed.scheme:
                return self.reply(400)
            if path == "/winter-ready":
                return self.reply(200, marker.encode("ascii"))
            if path == "/":
                return self.reply(302, Location="/alpha-zoo")
            if path == "/alpha-zoo" or path.removeprefix("/alpha-zoo/") in catalog and path.startswith("/alpha-zoo/"):
                return self.reply(200, html, "text/html; charset=utf-8")
            if path in assets:
                asset = assets[path]
                mime = {".js": "text/javascript", ".css": "text/css"}.get(asset.suffix)
                return self.reply(200, asset.read_bytes(), mime or mimetypes.guess_type(asset.name)[0] or "application/octet-stream")
            if path == "/sessions":  # The native layout always requests its sidebar.
                return self.reply(200, b"[]", "application/json")
            if path == "/alpha/list":
                try:
                    limit = int(params.get("limit", ["1000"])[0])
                except ValueError:
                    return self.reply(400)
                if not 1 <= limit <= 1000 or set(params) - {"limit", "zoo", "theme", "universe"}:
                    return self.reply(400)
                items = [r for r in rows if all(
                    r["zoo"] == vs[0] if k == "zoo" else vs[0] in r[k]
                    for k, vs in params.items() if k != "limit")]
                shown = items[:limit]
                return self.reply(200, _encoded(dict(status="ok", alphas=shown, total=len(items),
                                                     returned=len(shown), truncated=len(items)>limit)), "application/json")
            if path.startswith("/alpha/") and (aid := path[7:]) in catalog:
                a = catalog[aid]
                return self.reply(200, _encoded(dict(status="ok",
                    alpha=dict(id=aid, zoo=a.zoo, module_path=a.module_path, meta=a.meta),
                    source_code=registry.get_source(aid))), "application/json")
            return self.reply(404, b"Unavailable in the read-only Alpha Zoo.")

        do_HEAD = do_GET

        def denied(self):
            self.reply(405, b"Read-only.", Allow="GET, HEAD")

        do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = denied

    return Reader


def serve(port, marker):
    from src.factors.registry import Registry
    frontend = Path(sysconfig.get_path("purelib")).parent / "frontend" / "dist"
    handler = make_handler(frontend, Registry(), marker)
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        def stop_on_eof():
            # Winter keeps this pipe open and never sends any data. Parent exit or
            # the Stop button closes it even after a crash.
            os.read(0, 1)
            server.shutdown()
        threading.Thread(target=stop_on_eof, daemon=True).start()
        server.serve_forever(poll_interval=.2)


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "web" or not re.fullmatch("[a-f0-9]{40}", sys.argv[3]):
        raise SystemExit(2)
    serve(int(sys.argv[2]), sys.argv[3])
