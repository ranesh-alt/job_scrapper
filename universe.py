"""Startup universe (target: 1000+ India startups) + labelled pay data.

Sources, all free / public:
  1. Wellfound role pages crawled role x metro x page (?page=N works, ~20 distinct startups per page)
  2. YC open dataset (yc-oss.github.io): India-based YC companies
  3. LinkedIn company pages already looked up by the LinkedIn scraper (cache/li_company.json), startup-gated
  4. Inc42 funding headlines (funding.py)
Outputs:  cache/universe.json  {key: company}   and   cache/wf_listings.json  (every Wellfound listing seen, incl. pay text)
Resumable: cache/wf_crawl_done.json remembers finished pages.   Run:  python universe.py [pages]
"""
import json, re, sys, time, urllib.request
from pathlib import Path
import collector, funding

CACHE = Path(__file__).parent / "cache"
ROLES = ["product-manager", "business-development", "marketing-manager", "operations-manager", "sales-manager",
         "growth-marketing", "chief-of-staff", "program-manager", "strategy", "partnerships-manager",
         "customer-success-manager", "brand-manager"]
METROS = ["bangalore", "mumbai", "delhi", "hyderabad", "pune"]


def _j(name, default):
    f = CACHE / name
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else default


BROAD_ROLES = ["software-engineer", "frontend-developer", "backend-developer", "full-stack-developer", "designer", "product-designer", "data-scientist",
               "devops-engineer", "account-executive", "customer-success-manager", "content-marketing-manager", "recruiter", "finance-manager", "data-analyst"]


def crawl_wellfound(log=print, pages=5, roles=None, store="wf_listings.json", done_file="wf_crawl_done.json"):
    """roles=BROAD_ROLES enumerates startups through ANY role (engineering, design ...); stored apart so it never pollutes job data."""
    CACHE.mkdir(exist_ok=True)
    roles = roles or ROLES
    done, listings = set(_j(done_file, [])), _j(store, {})
    todo = [(r, m, p) for p in range(1, pages + 1) for m in METROS for r in roles if f"{r}/{m}/{p}" not in done]
    log(f"wellfound crawl: {len(todo)} pages to fetch ({len(done)} already done)")
    for i, (r, m, p) in enumerate(todo):
        try:
            for j in collector.fetch_wellfound(r, m, p):
                listings[j["id"]] = j
        except Exception as e:
            log(f"  {r}/{m}/{p}: {str(e)[:60]}")
            time.sleep(10); continue
        done.add(f"{r}/{m}/{p}")
        if i % 15 == 14:
            (CACHE / done_file).write_text(json.dumps(sorted(done)), encoding="utf-8")
            (CACHE / store).write_text(json.dumps(listings), encoding="utf-8")
            log(f"  {i + 1}/{len(todo)} pages, {len(listings)} listings, {len({v['organization'] for v in listings.values()})} startups")
        time.sleep(2.5)
    (CACHE / done_file).write_text(json.dumps(sorted(done)), encoding="utf-8")
    (CACHE / store).write_text(json.dumps(listings), encoding="utf-8")
    return listings


def yc_india(log=print):
    f = CACHE / "yc_oss.json"
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        raw = urllib.request.urlopen(urllib.request.Request("https://yc-oss.github.io/api/companies/all.json", headers={"User-Agent": collector.UA}), timeout=120).read()
        india = [{k: c.get(k) for k in ("name", "slug", "website", "team_size", "batch", "all_locations", "status", "isHiring", "one_liner", "industry")}
                 for c in json.loads(raw) if "india" in json.dumps([c.get("all_locations"), c.get("regions")]).lower()]
        f.write_text(json.dumps(india), encoding="utf-8")
    return json.loads(f.read_text(encoding="utf-8"))


def build(log=print):
    U = {}

    def add(name, **kw):
        k = funding.norm(name)
        if len(k) < 2:
            return
        u = U.setdefault(k, {"name": name, "sources": []})
        for a, b in kw.items():
            if b not in (None, "", []) and not u.get(a):
                u[a] = b
        if kw.get("source") and kw["source"] not in u["sources"]:
            u["sources"].append(kw["source"])
    for j in list(_j("wf_listings.json", {}).values()) + list(_j("wf_universe.json", {}).values()):
        add(j["organization"], source="wellfound", wf_url=j["organization_url"], size=j["headcount"], badges=j.get("wf_badges"))
    for c in yc_india(log):
        if c.get("status") == "Active":
            add(c["name"], source="yc", website=c.get("website"), yc_batch=c.get("batch"), size=str(c.get("team_size") or ""), hiring=c.get("isHiring"))
    for url, v in _j("li_company.json", {}).items():
        if v.get("v") == 3 and (v.get("headcount") or 0) <= 1000 and (v.get("founded") or 2010) >= collector.MIN_FOUNDED and not re.search(r"public|government|nonprofit", v.get("type") or "", re.I) \
                and not re.search(r"staffing|recruit|human resources|outsourc", v.get("industry") or "", re.I):
            add(url.rstrip("/").split("/")[-1].replace("-", " "), source="linkedin", li_url=url, size=str(v.get("headcount") or ""), founded=v.get("founded"), industry=v.get("industry"))
    for k, v in funding.load(log).items():
        add(v["company"], source="inc42", raised=v["amount"])
    (CACHE / "universe.json").write_text(json.dumps(U), encoding="utf-8")
    multi = sum(1 for u in U.values() if len(u["sources"]) > 1)
    log(f"universe: {len(U)} startups ({multi} seen in 2+ sources)")
    return U


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    if len(sys.argv) > 2 and sys.argv[2] == "broad":
        crawl_wellfound(print, n, BROAD_ROLES, "wf_universe.json", "wf_universe_done.json")
    else:
        crawl_wellfound(print, n)
    build(print)
