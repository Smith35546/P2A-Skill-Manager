"""One Edge app window, ephemeral loopback only. Never serves arbitrary disk paths."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import secrets
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import panel
from locations import Locations

STATIC = {"app.js": "text/javascript", "app.css": "text/css",
          "workflow.css": "text/css", "mark.svg": "image/svg+xml"}


class ReadOnlyWindow(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not write browsing paths or content to logs.

    def send(self, status, data=b"", kind="text/plain"):
        if status == 200 and kind == "text/html" and self.path == self.server.prefix:
            self.server.page_opened = True
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; img-src 'self'; connect-src 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.send(405)

    do_PUT = do_DELETE = do_PATCH = do_POST

    def do_GET(self):
        server = self.server
        if (self.headers.get("Host") != server.host or
                self.headers.get("Origin", server.origin) != server.origin or
                self.headers.get("Sec-Fetch-Site") == "cross-site"):
            return self.send(403)
        if not self.path.startswith(server.prefix):
            return self.send(404)
        path = self.path[len(server.prefix):]
        try:
            if path == "window":
                return self.window_open()
            if path == "":
                doc = (HERE / "index.html").read_bytes()
                demo = (HERE / "workflow.html").read_bytes()
                return self.send(200, doc.replace(b"<!--workflow-->", demo), "text/html")
            if path in STATIC:
                return self.send(200, (HERE / path).read_bytes(), STATIC[path])
            if path in server.api:
                data = json.dumps(server.api[path](), ensure_ascii=False, allow_nan=False).encode()
                return self.send(200, data, "application/json")
            self.send(404)
        except (ConnectionError, TimeoutError):
            return
        except panel.READ_ERRORS:
            self.send(503, b'{"error":"source_unavailable"}', "application/json")

    def window_open(self):
        # The heartbeat contains no records. It signals file changes without re-running reports.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        previous = None
        while True:
            current = modification_times(self.server.store)
            changed = previous is not None and previous != current
            previous = current
            self.wfile.write(b"data: changed\n\n" if changed else b"data: open\n\n")
            self.wfile.flush()
            self.server.until = time.monotonic() + 14
            time.sleep(4)


def modification_times(store):
    for_path = [panel.MONITOR / f for f in ("usage.sqlite3", "usage.sqlite3-wal", "runtime.json",
                "diagnostics.jsonl", "quota.json", "settings.json")]
    result = []
    for path in (panel.MONITOR, store / "manager.sqlite3", *for_path):
        try:
            result.append(path.stat().st_mtime_ns)
        except OSError:
            result.append(None)
    return result


def make_server(paths=None):
    paths = paths or Locations.read()
    server = ThreadingHTTPServer(("127.0.0.1", 0), ReadOnlyWindow)
    server.store = paths.store
    server.api = {"api/library":lambda: panel.library(paths.store,paths.ledger),
                  "api/monitor":lambda: panel.monitor(paths.store),
                  "api/history":lambda: panel.history(paths.ledger)}
    server.host = f"127.0.0.1:{server.server_port}"
    server.origin = "http://" + server.host
    server.prefix = "/" + secrets.token_urlsafe(24) + "/"
    server.page_opened = False
    server.until = time.monotonic() + 50
    server.timeout = 1
    return server


def open_window(factory=make_server):
    edge = next((Path(os.environ[k])/"Microsoft/Edge/Application/msedge.exe"
                 for k in ("ProgramFiles(x86)", "ProgramFiles") if os.environ.get(k)
                 and (Path(os.environ[k])/"Microsoft/Edge/Application/msedge.exe").is_file()),None)
    if not edge:
        raise FileNotFoundError("未找到 Microsoft Edge。")
    with factory() as server:
        def launch():
            return subprocess.Popen([str(edge), "--app=" + server.origin + server.prefix],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        browser = launch()
        check_at = time.monotonic() + 5
        while time.monotonic() < server.until:
            server.handle_request()
            # Edge can hand --app to a closing browser and exit 0 without loading the URL.
            # Retry just the original window once, never a request or a management action.
            if browser is not None and time.monotonic() >= check_at:
                if browser.poll() == 0 and not server.page_opened:
                    launch()
                browser = None


if __name__ == "__main__":
    open_window()
