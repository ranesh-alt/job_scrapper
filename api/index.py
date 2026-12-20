"""Vercel entry point for the hosted dashboard.

Every request: check the sign-in cookie -> bring /tmp/mesa-data up to date from Supabase Storage (only objects that changed)
-> hand the request to mesa.api.handle (the same code the local dashboard runs) -> after a successful change, upload the files
it changed (decisions, ledger, batches). Reading the job boards never happens here: the office computer does that.

Env (Vercel project settings): SUPABASE_URL, SUPABASE_SECRET_KEY, DASHBOARD_PASSWORD, SESSION_SECRET.
"""
import os, sys, time, hmac, hashlib, json, gzip, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault("MESA_DATA_DIR", "/tmp/mesa-data")
os.environ.setdefault("MESA_CACHE_DIR", "/tmp/mesa-cache")
os.environ["MESA_DISABLE_REFRESH"] = "1"
os.environ["MESA_HOSTED"] = "1"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mesa import api, cloud  # noqa: E402

DATA = Path(os.environ["MESA_DATA_DIR"])
(DATA / "batches").mkdir(parents=True, exist_ok=True)
Path(os.environ["MESA_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
COOKIE = "mesa_s"
DAYS = 30
_seen = {}            # object name -> updated_at already on /tmp
_last = [0.0]
_lock = threading.Lock()


# ---------------- sign-in ----------------
def _secret():
    return (os.environ.get("SESSION_SECRET") or os.environ.get("DASHBOARD_PASSWORD") or "").encode()


def _token(exp):
    return f"{exp}.{hmac.new(_secret(), str(exp).encode(), hashlib.sha256).hexdigest()}"


def _signed_in(cookie_header):
    for part in (cookie_header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            exp, _, sig = v.partition(".")
            if exp.isdigit() and int(exp) > time.time() and _secret() and hmac.compare_digest(v, _token(int(exp))):
                return True
    return False


LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mesa job sourcing · sign in</title><link rel="icon" href="/assets/mesa-favicon.png">
<style>body{font:15px system-ui,-apple-system,Segoe UI,sans-serif;background:#f6f6f3;color:#1d1d1b;display:grid;place-items:center;min-height:100vh;margin:0}
form{background:#fff;border:1px solid #e4e4de;border-radius:14px;padding:32px 30px;width:320px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
img{height:34px;margin-bottom:18px}h1{font-size:18px;margin:0 0 4px}p{color:#666;margin:0 0 18px;font-size:13.5px}
input{width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid #d6d6cf;border-radius:8px;font:inherit;margin-bottom:12px}
button{width:100%;padding:10px;border:0;border-radius:8px;background:#0f6b5c;color:#fff;font:600 14px inherit;cursor:pointer}
.err{color:#b42318;font-size:13px;margin:-4px 0 12px}</style></head><body>
<form method="post" action="/login"><img src="/assets/mesa-logo.png" alt="Mesa School of Business"><h1>Job sourcing</h1><p>Enter the team password.</p>
__ERR__<input type="password" name="password" autofocus required autocomplete="current-password" aria-label="Password"><button>Sign in</button></form></body></html>"""


# ---------------- cloud sync ----------------
def _sync_down(force=False):
    with _lock:
        if not force and time.time() - _last[0] < 8:
            return
        remote = {**cloud.listing(""), **cloud.listing("batches/")}
        for name, upd in remote.items():
            if _seen.get(name) == upd:
                continue
            b = cloud.get(name)
            if b is None:
                continue
            if name == "jobs.json.gz":
                (DATA / "jobs.json").write_bytes(gzip.decompress(b))
            else:
                (DATA / name).parent.mkdir(parents=True, exist_ok=True)
                (DATA / name).write_bytes(b)
            _seen[name] = upd
        for f in (DATA / "batches").glob("*.json"):          # a batch deleted in the cloud
            if "batches/" + f.name not in remote:
                f.unlink()
        _last[0] = time.time()


def _snapshot():
    out = {}
    for f in [DATA / n for n in cloud.SHARED] + list((DATA / "batches").glob("*.json")):
        if f.exists():
            out[str(f.relative_to(DATA)).replace("\\", "/")] = (f.stat().st_mtime_ns, f.stat().st_size)
    return out


def _sync_up(before):
    after = _snapshot()
    changed = [n for n, v in after.items() if before.get(n) != v]
    for n in changed:
        cloud.put(n, (DATA / n).read_bytes())
    if changed:
        _seen.clear(); _last[0] = 0          # re-read update times next request
    return changed


# ---------------- handler ----------------
class handler(BaseHTTPRequestHandler):
    def _send(self, status, body=b"", headers=None):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body if isinstance(body, bytes) else body.encode())

    def _login_page(self, err=""):
        html = LOGIN.replace("__ERR__", f'<div class="err">{err}</div>' if err else "")
        self._send(401 if err else 200, html, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                                              "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; frame-ancestors 'none'"})

    def _route(self):
        path = urlsplit(self.path).path
        host = (self.headers.get("host") or "").lower()
        if path == "/login" and self.command == "POST":
            n = int(self.headers.get("content-length") or 0)
            pw = (parse_qs(self.rfile.read(min(n, 4096)).decode("utf-8", "replace")).get("password") or [""])[0]
            want = os.environ.get("DASHBOARD_PASSWORD") or ""
            if want and hmac.compare_digest(pw.encode(), want.encode()):
                exp = int(time.time()) + DAYS * 86400
                return self._send(303, b"", {"Location": "/", "Set-Cookie": f"{COOKIE}={_token(exp)}; Path=/; Max-Age={DAYS * 86400}; HttpOnly; Secure; SameSite=Lax"})
            time.sleep(1.5)
            return self._login_page("That password is not right.")
        if path == "/logout":
            return self._send(303, b"", {"Location": "/login", "Set-Cookie": f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"})
        if path.startswith("/assets/mesa-"):
            pass                                                     # logo on the sign-in page
        elif not _signed_in(self.headers.get("cookie")):
            if path == "/login" or not path.startswith("/api/"):
                return self._login_page()
            return self._send(401, json.dumps({"error": "Your sign-in has expired. Reload the page and sign in again."}), {"Content-Type": "application/json"})
        elif path == "/login":
            return self._send(303, b"", {"Location": "/"})
        body = b""
        if self.command == "POST":
            # the request must come from this dashboard (same site), checked here on the real host name
            origin = self.headers.get("origin")
            local = host.split(":")[0] in ("localhost", "127.0.0.1")
            if origin is not None and origin.lower() not in (f"https://{host}",) + ((f"http://{host}",) if local else ()):
                return self._send(403, json.dumps({"error": "This action can only be started from the dashboard itself."}), {"Content-Type": "application/json"})
            n = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(min(n, api.MAX_BODY + 1))
        try:
            _sync_down(force=self.command == "POST")
        except Exception as e:
            if not (DATA / "jobs.json").exists():
                return self._send(503, json.dumps({"error": f"The online copy of the results could not be read ({type(e).__name__}). Try again in a minute."}), {"Content-Type": "application/json"})
        hdrs = {k.lower(): v for k, v in self.headers.items() if k.lower() not in ("origin", "referer")}
        hdrs["host"] = "localhost"
        before = _snapshot() if self.command == "POST" else None
        r = api.handle(self.command, self.path, hdrs, body)
        if before is not None and r.status < 400:
            try:
                _sync_up(before)
            except Exception as e:
                r = api._error(502, f"The change was made but could not be saved online ({type(e).__name__}). Reload the page and try again.")
        h = dict(r.headers)
        body = r.body
        if len(body) > 2048 and "gzip" in (self.headers.get("accept-encoding") or "") and "Content-Encoding" not in h:
            body = gzip.compress(body, 6)
            h["Content-Encoding"] = "gzip"; h["Vary"] = "Accept-Encoding"
        if "Content-Security-Policy" in h:
            h["Content-Security-Policy"] = h["Content-Security-Policy"].replace("form-action 'none'", "form-action 'self'")
        self._send(r.status, body, h)

    def do_GET(self):
        self._route()

    def do_HEAD(self):
        self._route()

    def do_POST(self):
        self._route()
