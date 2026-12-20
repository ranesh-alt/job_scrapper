"""Mesa job sourcing dashboard.

    python server.py                 -> http://localhost:8765  (opens the browser)
    python server.py --port 8766 --no-browser

All request handling lives in mesa/api.py (see the endpoint list there). This file only owns the socket:
it listens on 127.0.0.1 only, so the dashboard is never reachable from another computer.
"""
import argparse, socket, sys, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mesa import api

DEFAULT_PORT = 8765


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Mesa"
    sys_version = ""
    timeout = 15      # seconds a connection may sit silent (socket timeout): a request that promises a body and never sends it cannot hold a thread

    def _send(self, r, method="GET"):
        self.send_response(r.status)
        for k, v in r.headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(r.body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(r.body)

    def _reply(self, method):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > api.MAX_BODY:
            body, self.close_connection = b"x" * (api.MAX_BODY + 1), True      # do not read it; handle() answers 413
        else:
            try:
                body = self.rfile.read(n) if n > 0 else b""
            except (TimeoutError, OSError):
                body = None
            if body is None or len(body) < max(n, 0):      # the body never arrived in full: answer and drop the connection
                self.close_connection = True
                try:
                    self._send(api._error(408, "The request was not received in full. Try again."), method)
                except OSError:
                    pass
                return
        r = api.handle(method, self.path, dict(self.headers.items()), body)
        self.send_response(r.status)
        for k, v in r.headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(r.body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(r.body)

    def do_GET(self):
        self._reply("GET")

    def do_HEAD(self):
        self._reply("HEAD")

    def do_POST(self):
        self._reply("POST")

    def do_PUT(self):
        self._reply("PUT")

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT      # all answered with 405 by api.handle

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # on Windows, address reuse would let two copies listen on the same port

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Mesa job sourcing dashboard (this computer only)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true", help="do not open the dashboard in the browser")
    a = ap.parse_args(argv)
    url = f"http://localhost:{a.port}"
    try:
        srv = Server(("127.0.0.1", a.port), Handler)
    except OSError:
        print(f"The dashboard is already running. Open {url} in your browser.")
        if not a.no_browser:
            webbrowser.open(url)
        return 1
    print(f"Mesa job sourcing at {url}   (keep this window open; press Ctrl+C to stop)", flush=True)
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
