"""Second company-verification source: AmbitionBox company overview pages (headless Edge, no login).
Gives global employee count, founding year and HQ. Used for companies LinkedIn/Wellfound could not verify.
Cache: cache/ab_company.json  {norm(name): {"hc_lo", "hc_hi", "founded", "hq", "name", "slug"} or {"miss": true}}
Run:  python ambitionbox.py [max_companies]
"""
import json, re, sys, time
from pathlib import Path

CACHE = Path(__file__).parent / "cache"
F = CACHE / "ab_company.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 Edg/124.0"
SUFFIX = re.compile(r"\b(private|pvt\.?|limited|ltd\.?|llp|inc\.?|technologies|technology|tech|labs?|solutions|software|india|ai|\.com|\.ai|\.io)\b", re.I)


def load():
    return json.loads(F.read_text(encoding="utf-8")) if F.exists() else {}


def _slugs(org):
    base = re.sub(r"\s*[-–|(].*$", "", org).strip() or org
    full = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")
    short = re.sub(r"[^a-z0-9]+", "-", SUFFIX.sub(" ", base).lower()).strip("-")
    return list(dict.fromkeys(s for s in (full, short) if s))


def _range(s):
    s = (s or "").lower().replace(",", "").replace("k", "000")
    m = re.match(r"\s*(\d+)\s*-\s*(\d+)", s) or re.match(r"\s*(\d+)\+?", s)
    if not m: return None, None
    lo = int(m.group(1)); hi = int(m.group(2)) if m.lastindex and m.lastindex >= 2 else None
    return lo, hi


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", SUFFIX.sub(" ", (s or "").lower()))


def lookup(orgs, log=print, limit=200):
    from playwright.sync_api import sync_playwright
    import funding
    cache = load()
    todo = [o for o in dict.fromkeys(orgs) if funding.norm(o) not in cache][:limit]
    log(f"AmbitionBox: {len(todo)} companies to look up")
    hits = 0
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_context(locale="en-US", user_agent=UA).new_page()
        try:
            for i, o in enumerate(todo):
                rec = {"miss": True}
                for sl in _slugs(o):
                    try:
                        pg.goto(f"https://www.ambitionbox.com/overview/{sl}-overview", wait_until="domcontentloaded", timeout=40000)
                        time.sleep(1.5)
                        title = pg.title()
                        m = re.match(r"Life at (.+?)\s*:", title)
                        if not m or not (_norm(m.group(1)).startswith(_norm(o)[:6]) or _norm(o).startswith(_norm(m.group(1))[:6])):
                            continue
                        t = pg.evaluate("document.body.innerText")
                        g = lambda k: (re.search(k + r"\s*\n\s*([^\n]+)", t) or [None, None])[1]
                        lo, hi = _range(g("Global Employee Count") or g("Employees"))
                        fy = re.search(r"(19|20)\d\d", g("Founded in") or "")
                        rec = {"name": m.group(1).strip(), "slug": sl, "hc_lo": lo, "hc_hi": hi, "founded": int(fy.group()) if fy else None,
                               "hq": g("Headquarters"), "ownership": g("Ownership") or g("Type")}
                        hits += 1
                        break
                    except Exception as e:
                        log(f"  {o}: {str(e)[:60]}")
                cache[funding.norm(o)] = rec
                if i % 20 == 19:
                    F.write_text(json.dumps(cache), encoding="utf-8"); log(f"  {i + 1}/{len(todo)} looked up, {hits} found")
                time.sleep(1.0)
        finally:
            b.close()
            F.write_text(json.dumps(cache), encoding="utf-8")
    log(f"AmbitionBox: found {hits} of {len(todo)}")
    return cache


def apply(jobs):
    """Fill headcount / founded for jobs whose company is still unverified."""
    import funding
    cache = load()
    for j in jobs:
        r = cache.get(funding.norm(j["organization"]))
        if not r or r.get("miss"):
            continue
        base = _norm(re.sub(r"\s*[-–|(].*$", "", j["organization"]).strip() or j["organization"])
        an = _norm(r.get("name"))
        short, long_ = sorted((base, an), key=len)
        if not (base == an or (len(short) >= 6 and long_.startswith(short))):   # generic / partial name: not trusted
            continue
        j["ab"] = r
        if j.get("headcount_n") is None and r.get("hc_lo") is not None:
            j["headcount_n"] = r["hc_lo"] if r.get("hc_hi") is None else r["hc_hi"]   # use the top of the band: conservative for the 1,000 cap
            j["headcount"] = f"{r['hc_lo']}-{r['hc_hi']}" if r.get("hc_hi") else f"{r['hc_lo']}+"
        if not j.get("org_founded") and r.get("founded"):
            j["org_founded"] = r["founded"]


if __name__ == "__main__":
    import pipeline
    d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
    orgs = [j["organization"] for j in d["jobs"] if "not verified" in (j.get("fit_reason") or "")]
    # companies with listed high pay first: they are one verification away from core
    orgs.sort(key=lambda o: -max(((j.get("pay_ge") or {}).get("20") or 0) for j in d["jobs"] if j["organization"] == o))
    lookup(orgs, limit=int(sys.argv[1]) if len(sys.argv) > 1 else 300)
    pipeline.rescore()
