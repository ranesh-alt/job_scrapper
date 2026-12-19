"""Direct company job boards (Greenhouse / Lever / Ashby public JSON). Free, official, fresh, no scraping fragility.

discover(universe): guess board slugs from startup names, keep a board only if it has a job located in India
                    (guards against slug collisions with unrelated companies). Cached in cache/ats_boards.json.
fetch_jobs():       pull every known board and normalise to the pipeline's job shape.
Run:  python ats.py discover [max_companies]     |     python ats.py fetch
"""
import html, json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

CACHE = Path(__file__).parent / "cache"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
INDIA = re.compile(r"india|bengaluru|bangalore|mumbai|delhi|gurgaon|gurugram|noida|hyderabad|chennai|kolkata|pune|ahmedabad", re.I)
URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}?includeCompensation=true",
}


def _get(url, timeout=20):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout)
        return json.loads(r.read())
    except Exception:
        return None


def slugs(name):
    n = re.sub(r"[^a-z0-9 ]", " ", name.lower())
    words = [w for w in n.split() if w not in ("pvt", "ltd", "private", "limited", "inc", "technologies", "technology", "labs")]
    out = []
    for s in ("".join(words), "-".join(words), "".join(n.split()), words[0] if words and len(words[0]) >= 5 else None):
        if s and s not in out and len(s) >= 3:
            out.append(s)
    return out[:3]


def _norm_jobs(ats, data):
    """-> list of (title, location, posted_iso, url, pay_text, extra) for every job on a board."""
    out = []
    if ats == "greenhouse":
        for j in (data or {}).get("jobs", []):
            out.append((j.get("title"), (j.get("location") or {}).get("name", ""), (j.get("first_published") or j.get("updated_at") or "")[:19], j.get("absolute_url"), "", {"id": j.get("id")}))
    elif ats == "lever":
        for j in data if isinstance(data, list) else []:
            sr, pay = j.get("salaryRange"), ""
            if sr and sr.get("min"):
                pay = f"{sr.get('currency','')} {sr['min']}-{sr.get('max','')} /{sr.get('interval','')}"
            cats = j.get("categories") or {}
            loc = ", ".join(cats.get("allLocations") or [cats.get("location") or ""])
            ts = datetime.fromtimestamp(j["createdAt"] / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") if j.get("createdAt") else ""
            out.append((j.get("text"), loc, ts, j.get("hostedUrl"), pay, {"id": j.get("id"), "remote": j.get("workplaceType")}))
    elif ats == "ashby":
        for j in (data or {}).get("jobs", []):
            if j.get("isListed") is False:
                continue
            comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
            loc = j.get("location") or ""
            for sec in j.get("secondaryLocations") or []:
                loc += ", " + (sec.get("location") or "")
            out.append((j.get("title"), loc, (j.get("publishedAt") or "")[:19], j.get("jobUrl"), comp, {"id": j.get("id"), "remote": "Remote OK" if j.get("isRemote") else None}))
    return out


def probe(company):
    """Try slug guesses on each ATS; return [(ats, slug)] for boards with an India-located job."""
    found = []
    for s in slugs(company):
        for ats, u in URLS.items():
            data = _get(u.format(s=s))
            jobs = _norm_jobs(ats, data) if data else []
            if jobs and any(INDIA.search(j[1] or "") for j in jobs):
                found.append((ats, s))
        if found:
            break
    return found


def discover(universe, log=print, max_companies=400, workers=8):
    f = CACHE / "ats_boards.json"
    boards = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    now = time.time()
    todo = [(k, u["name"]) for k, u in universe.items() if k not in boards or now - boards[k]["checked"] > 14 * 86400][:max_companies]
    log(f"ATS discovery: probing {len(todo)} companies ({len(boards)} cached)")

    def one(t):
        k, name = t
        return k, name, probe(name)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (k, name, found) in enumerate(ex.map(one, todo)):
            boards[k] = {"name": name, "boards": found, "checked": now}
            if i % 100 == 99:
                f.write_text(json.dumps(boards), encoding="utf-8"); log(f"  {i + 1}/{len(todo)} probed, boards so far: {sum(1 for b in boards.values() if b['boards'])}")
    f.write_text(json.dumps(boards), encoding="utf-8")
    n = sum(1 for b in boards.values() if b["boards"])
    log(f"ATS boards with India jobs: {n} of {len(boards)} companies")
    return boards


def fetch_jobs(log=print, workers=8):
    f = CACHE / "ats_boards.json"
    boards = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    tasks = [(b["name"], ats, s) for b in boards.values() for ats, s in b["boards"]]

    def one(t):
        name, ats, s = t
        data = _get(URLS[ats].format(s=s), 30)
        return name, ats, s, (_norm_jobs(ats, data) if data else [])
    raw = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for name, ats, s, jobs in ex.map(one, tasks):
            for title, loc, posted, url, pay, extra in jobs:
                if not title or not INDIA.search(loc or ""):
                    continue
                raw.append({"source": ats, "id": f"{ats}-{s}-{extra.get('id')}", "title": title, "organization": name, "organization_url": "",
                            "organization_logo": None, "url": url, "date_posted": posted or None,
                            "locations_normalized": [x.strip() for x in re.split(r";|\|", loc) if x.strip()] if (";" in loc or "|" in loc) else [loc.strip()],
                            "ai_work_arrangement": extra.get("remote"), "job_type": "full-time", "ctc": pay, "experience": "", "headcount": "", "headcount_n": None,
                            "company_site": True})
    log(f"company job boards: {len(tasks)} boards -> {len(raw)} India jobs")
    return raw


if __name__ == "__main__":
    import universe
    if len(sys.argv) > 1 and sys.argv[1] == "fetch":
        r = fetch_jobs()
        print(len(r), [(j["organization"], j["title"], j["date_posted"]) for j in r[:5]])
    else:
        discover(json.loads((CACHE / "universe.json").read_text(encoding="utf-8")) if (CACHE / "universe.json").exists() else universe.build(),
                 max_companies=int(sys.argv[2]) if len(sys.argv) > 2 else 400)
