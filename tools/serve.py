"""Serve ``dist/`` on this computer, to try the game before publishing it.

What this script does, exactly: it serves the built files under
``http://127.0.0.1:8123/freecell/``, on this computer only, with the right file
types and with the Content-Security-Policy the server should send for
``/freecell/``. A rule that would block the game on the site therefore blocks it
here too.

Usage: python tools/build.py && python tools/serve.py
"""

from __future__ import annotations

import http.server
from functools import partial
from pathlib import Path

PORT = 8123
CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
DIST = Path(__file__).resolve().parent.parent / "dist"


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".wasm": "application/wasm",
        ".svg": "image/svg+xml",
    }

    def translate_path(self, path: str) -> str:
        return super().translate_path(path.removeprefix("/freecell"))

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), partial(Handler, directory=str(DIST)))
    print(f"http://127.0.0.1:{PORT}/freecell/")
    server.serve_forever()
