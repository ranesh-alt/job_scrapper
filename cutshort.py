"""Cutshort (startup job board) via its server-rendered listing pages. Plain HTTP, no login.
Each page embeds 50 jobs with: title, pay range, posted date, experience, company size/founded/stage/type and an
agency flag (hiringForClient). We sweep role pages x Tier-1 cities and keep the last 10 days.
"""
import json, re, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
ROLES = ["product-manager", "business-developer", "sales", "digital-marketing", "account-management", "product-strategy", "marketing",
         "operations", "startup"]
CITIES = ["", "bangalore-bengaluru", "mumbai", "delhi-ncr-gurgaon-noida", "hyderabad", "pune"]


def _page(slug):
    u = f"https://cutshort.io/jobs/{slug}"
    try:
        b = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=30).read().decode("utf8", "replace")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', b, re.S)
        q = json.loads(m.group(1))["props"]["pageProps"]["dehydratedState"]["queries"]
        for x in q:
            pd = (((x.get("state") or {}).get("data") or {}).get("data") or {}).get("pageData")
            if pd and pd.get("jobs"):
                return pd["jobs"]
    except Exception:
        pass
    return []


def _size_lo(s):
    m = re.match(r"\s*(\d[\d,]*)", str(s or ""))
    return int(m.group(1).replace(",", "")) if m else None


def fetch(log=print):
    slugs = [f"{r}-jobs" + (f"-in-{c}" if c else "") for r in ROLES for c in CITIES]
    raw = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        for jobs in ex.map(lambda s: (time.sleep(0.8), _page(s))[1], slugs):
            for x in jobs:
                raw[x["_id"]] = x
    out = []
    for x in raw.values():
        f = x.get("jobFactSummary") or {}
        c = x.get("companyDetails") or {}
        size = c.get("size")
        out.append({
            "source": "cutshort", "id": f"cs-{x['_id']}", "title": (x.get("headline") or "").strip(), "organization": (c.get("name") or f.get("companyName") or "").strip(),
            "organization_url": f"https://cutshort.io/company/{c.get('alias')}" if c.get("alias") else "", "organization_logo": c.get("logo"),
            "url": x.get("publicUrl"), "date_posted": (f.get("postedDate") or "")[:19] or None,
            "locations_normalized": [l.replace(" (Bangalore)", "") for l in (x.get("locations") or [])], "ai_work_arrangement": None,
            "job_type": "full-time", "ctc": (f.get("salary") or "").replace(" / yr", ""), "experience": f.get("experience") or "",
            "exp_min": (x.get("expRange") or {}).get("min"), "headcount": size or "", "headcount_n": _size_lo(size),
            "org_founded": c.get("founded"), "cs_stage": c.get("stage"), "cs_type": c.get("type"), "agency": bool(x.get("hiringForClient") or c.get("hiringForClient")),
            "tagline": re.sub(r"<[^>]+>", " ", c.get("description") or "")[:300], "in_universe": bool(size),
        })
    log(f"cutshort: {len(slugs)} pages -> {len(out)} unique listings")
    return out
