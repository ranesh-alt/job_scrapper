"""Job scraper backend (stdlib only). Run: python server.py  ->  http://localhost:8765

Pulls jobs posted in the last 24h from the Fantastic.jobs `active-jb` endpoint
(LinkedIn, Wellfound, Y Combinator) for 7 role categories and caches them on disk.
The page load NEVER hits the API; only the Refresh button does (API credits are limited).
"""
import json, os, re, time, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent
CACHE = ROOT / "cache" / "jobs.json"
API = "https://data.fantastic.jobs/v1/active-jb"
PORT = 8765


def load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

load_env()
KEY = os.environ.get("FANTASTIC_JOBS_API_KEY", "")

# category -> Google-style title query (see docs: "phrase", OR, -exclude)
CATEGORIES = {
    "Founder's Office": '"founders office" OR "founder\'s office" OR "chief of staff" OR "founders associate" OR "founder associate"',
    "Strategy & Consulting": 'strategy OR strategic OR consultant OR consulting',
    "Growth": 'growth',
    "Product Management": '"product manager" OR "product management" OR "product owner" OR "associate product manager"',
    "Business Operations": '"business operations" OR "business operation" OR bizops OR "business ops" OR "business operations manager"',
    "Marketing": 'marketing',
    "Finance": 'finance OR financial OR "finance manager"',
}
SOURCES = "linkedin,wellfound,ycombinator"
# local classifier for the combined Wellfound / YC requests (they are tiny feeds, so one request each)
CAT_RE = {
    "Founder's Office": r"founder.?s?\s+(office|associate)|chief of staff",
    "Strategy & Consulting": r"strateg|consult",
    "Growth": r"growth",
    "Product Management": r"product (manager|management|owner)",
    "Business Operations": r"business (operations?|ops)|bizops",
    "Marketing": r"marketing",
    "Finance": r"financ",
}
# flat keyword OR (nested parens/phrases returned 0 on Wellfound); CAT_RE narrows it down afterwards
ALL_QUERY = "marketing OR growth OR strategy OR strategic OR consultant OR consulting OR finance OR financial OR founder OR founders OR chief OR product OR business OR bizops"
KEEP = ["id", "date_created", "title", "organization", "organization_url", "organization_logo", "url", "source",
        "date_posted", "locations_normalized", "location_type", "ai_work_arrangement",
        "ai_employment_type", "ai_experience_level", "seniority", "salary", "ai_salary_currency",
        "ai_salary_min_value", "ai_salary_max_value", "ai_salary_unit_text", "ai_key_skills",
        "org_linkedin_industry", "org_linkedin_headcount", "org_linkedin_size"]


def fetch_category(cat, query, limit, location, sources):
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    p = {"time_frame": "24h", "limit": limit, "source": sources, "title": query,
         "exclude_recruiter_fields": "true"}
    # Wellfound/YC "date_posted" is the original listing date (often days old); time_frame=24h already
    # limits them to jobs newly indexed in the last 24h. Only LinkedIn gets the strict posted-date filter.
    if sources == "linkedin":
        p["date_posted_gte"] = since
    if location:
        p["location"] = location
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(p),
                                 headers={"Authorization": f"Bearer {KEY}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        hdr = {k.lower(): v for k, v in r.headers.items()}
        data = json.load(r)
    jobs = [{**{k: j.get(k) for k in KEEP}, "category": cat or ""} for j in data]
    return cat, jobs, hdr, len(data)


def refresh(limit, location):
    if not KEY:
        raise RuntimeError("FANTASTIC_JOBS_API_KEY missing (put it in .env)")
    by_id, counts, errors, hdr = {}, {}, {}, {}
    start_balance, total = 0, 0
    # LinkedIn dominates volume, so Wellfound and YC get their own request each (all categories at once,
    # classified locally) - otherwise they get crowded out and show 0.
    other = max(10, int(limit * 1.5))
    tasks = [(c, q, limit, "linkedin") for c, q in CATEGORIES.items()] +             [(None, ALL_QUERY, other, "wellfound"), (None, ALL_QUERY, other, "ycombinator")]
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [(ex.submit(fetch_category, c, q, n, location if src == "linkedin" else "", src), c, src) for c, q, n, src in tasks]
        for f, cat, src in futs:
            try:
                _, jobs, h, n = f.result()
                hdr = h
                # headers lag under concurrency, so rebuild the balance: remaining_i + this_request_i = start
                start_balance = max(start_balance, int(h.get("x-api-jobs-remaining", 0)) + n)
                total += n
                counts[f"{cat or 'all'} [{src}]"] = len(jobs)
                for j in jobs:  # a job matching 2 categories keeps both tags
                    cats = [cat] if cat else [c for c, rx in CAT_RE.items() if re.search(rx, j["title"] or "", re.I)]
                    if not cats:
                        continue
                    if j["id"] in by_id:
                        by_id[j["id"]]["categories"] += [c for c in cats if c not in by_id[j["id"]]["categories"]]
                    else:
                        j["categories"] = cats; by_id[j["id"]] = j
            except urllib.error.HTTPError as e:
                errors[f"{cat or 'all'} [{src}]"] = f"HTTP {e.code}: {e.read().decode()[:200]}"
            except Exception as e:
                errors[f"{cat or 'all'} [{src}]"] = str(e)
    jobs = sorted(by_id.values(), key=lambda j: j["date_posted"] or "", reverse=True)
    out = {"fetched_at": datetime.now(timezone.utc).isoformat(), "limit_per_category": limit,
           "location": location, "counts": counts, "errors": errors, "jobs": jobs,
           "credits_remaining": start_balance - total, "credits_used": total, "credits_limit": hdr.get("x-api-jobs-limit"),
           "requests_remaining": hdr.get("x-api-requests-remaining")}
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps(out))
    return out


import re
NOISE = re.compile(r"\b(teacher|tutor|nurse|counsell?or|technician|driver|developer|software engineer|"
                   r"account executive|account manager|sales representative|sap\b|plumber|chef|cashier)\b", re.I)


def clean(data):
    """Drop obvious non-matches, merge the same role posted in many cities. Pure post-processing."""
    merged = {}
    for j in data.get("jobs", []):
        if NOISE.search(j["title"] or ""):
            continue
        k = ((j["organization"] or "").lower(), (j["title"] or "").lower())
        if k in merged:
            m = merged[k]
            for l in j["locations_normalized"] or []:
                if l not in m["locations_normalized"]:
                    m["locations_normalized"].append(l)
            m["categories"] = sorted(set(m["categories"]) | set(j["categories"]))
        else:
            j["locations_normalized"] = list(j["locations_normalized"] or [])
            merged[k] = j
    data["jobs"] = list(merged.values())
    return data


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/api/jobs":
            self._send(200, json.dumps(clean(json.loads(CACHE.read_text())) if CACHE.exists() else {"jobs": [], "fetched_at": None}))
        else:
            self._send(404, '{"error":"not found"}')

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/refresh":
            q = urllib.parse.parse_qs(u.query)
            limit = max(1, min(100, int(q.get("limit", ["15"])[0])))
            location = q.get("location", [""])[0].strip()
            try:
                self._send(200, json.dumps(clean(refresh(limit, location))))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)}))
        else:
            self._send(404, '{"error":"not found"}')

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"Job scraper running at http://localhost:{PORT}  (Ctrl+C to stop)")
    import threading, webbrowser
    threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
