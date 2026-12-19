"""Mesa job sourcing tool. Run: python server.py -> http://localhost:8765
GET  /api/jobs        cached results (page load never scrapes)
POST /api/refresh     starts a full scrape in the background (Wellfound + YC + LinkedIn)
GET  /api/status      progress of the running scrape
GET  /api/export.csv  the 8 agreed columns (+ pay, flags) for the Google Sheet
"""
import csv, io, json, threading, webbrowser, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import pipeline

ROOT = Path(__file__).parent
PORT = 8765
COLS = ["Posted date", "Company", "Role title", "Job profile", "Role family", "Sector", "Location", "Compensation (as stated)", "Work mode", "Funding stage",
        "Org headcount", "Link", "Pay-capacity tier", "Signals", "Source", "Flags"]


def load():
    return json.loads(pipeline.OUT.read_text(encoding="utf-8")) if pipeline.OUT.exists() else {"jobs": [], "excluded": [], "fetched_at": None}


def to_csv(d, ideal="20"):
    out = io.StringIO(); w = csv.writer(out); w.writerow(COLS)
    for j in d["jobs"]:
        w.writerow([(j["date_posted"] or "")[:10], j["organization"], j["title"], j.get("profile", ""), j["family"], ", ".join(j.get("sectors") or []),
                    "; ".join(j["locations_normalized"]), j["ctc"] or "Not disclosed", j.get("work_mode", ""), ((j.get("funding") or {}).get("stage") or ""),
                    j["headcount"], j["url"], j.get("tier", ""), "; ".join(j.get("signals") or []), j["source"], "; ".join(j["flags"])])
    return "\ufeff" + out.getvalue()  # BOM so Excel shows the rupee sign correctly


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json", extra=None):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p in ("/", "/index.html"):
            self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif p.startswith("/assets/") and p.count("/") == 2 and (ROOT / p.lstrip("/")).is_file():   # logo + favicon only (flat folder, no traversal)
            f = ROOT / p.lstrip("/")
            self._send(200, f.read_bytes(), {"png": "image/png", "svg": "image/svg+xml", "webp": "image/webp"}.get(f.suffix.lstrip("."), "application/octet-stream"), {"Cache-Control": "max-age=86400"})
        elif p == "/api/jobs":
            self._send(200, json.dumps(load()))
        elif p == "/api/status":
            self._send(200, json.dumps(pipeline.PROGRESS))
        elif p == "/api/export.csv":
            self._send(200, to_csv(load(), (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("ideal") or ["20"])[0]), "text/csv; charset=utf-8", {"Content-Disposition": "attachment; filename=mesa_jobs.csv"})
        else:
            self._send(404, '{"error":"not found"}')

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path == "/api/refresh":
            if pipeline.PROGRESS["running"]:
                return self._send(409, json.dumps({"error": "already running"}))
            threading.Thread(target=lambda: _safe(), daemon=True).start()
            self._send(202, json.dumps({"started": True}))
        else:
            self._send(404, '{"error":"not found"}')

    def log_message(self, *a):
        pass


def _safe():
    try:
        pipeline.run_all()
    except Exception as e:
        print("run failed:", e)


if __name__ == "__main__":
    print(f"Mesa job sourcing at http://localhost:{PORT}  (Ctrl+C to stop)")
    threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
