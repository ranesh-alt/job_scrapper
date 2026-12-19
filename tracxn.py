"""Company funding + one-line description from public Tracxn company pages (plain HTTP, no login).

For each company we find its Tracxn page through a web search, check the page really is that company, and read:
  stage (Seed / Series A / ...), total funding, number of rounds, latest round + date, lead investors,
  founded year, HQ, employee count, and the "operates as ..." one-liner.
Cache: cache/tracxn.json  {funding.norm(org): {...} or {"miss": true}}
Run:  python tracxn.py [max_companies]
"""
import html, json, random, re, sys, time, urllib.parse, urllib.request
from pathlib import Path

CACHE = Path(__file__).parent / "cache"
F = CACHE / "tracxn.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
SUFFIX = re.compile(r"\b(private|pvt\.?|limited|ltd\.?|llp|inc\.?|technologies|technology|tech|labs?|solutions|software|india|ai|hq|app|\.com|\.ai|\.io|\.co|\.in)\b", re.I)
STAGES = r"Series [A-K]\d?|Pre-?Seed|Seed|Pre-?Series [A-D]|Angel|Public|Acquired|Unfunded|Funding Raised|Conventional Debt|Private Equity|Bootstrapped|Deadpooled|Grant"


def load():
    return json.loads(F.read_text(encoding="utf-8")) if F.exists() else {}


def _get(url, timeout=25):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}), timeout=timeout).read().decode("utf-8", "replace")


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", SUFFIX.sub(" ", (s or "").lower()))


def _clean_name(org):
    return re.sub(r"\s*[-–|(:].*$", "", org).strip() or org


def _search(name):
    """Tracxn company URLs for a name, best first (DuckDuckGo HTML, then Bing)."""
    q = urllib.parse.quote(f"site:tracxn.com/d/companies {name}")
    urls = []
    try:
        b = _get(f"https://html.duckduckgo.com/html/?q={q}")
        urls = [urllib.parse.unquote(u) for u in re.findall(r"uddg=([^\"&]+)", b)]
    except Exception:
        pass
    if not urls:
        try:
            b = _get(f"https://www.bing.com/search?q={q}")
            urls = re.findall(r"https://tracxn\.com/d/companies/[^\"<&\s]+", b)
        except Exception:
            pass
    out = []
    for u in urls:
        m = re.match(r"(https://tracxn\.com/d/companies/[^/]+/__[A-Za-z0-9_\-]+)", u)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def _money(t):
    m = re.search(r"\$\s*([\d.,]+)\s*([KMB])", t or "")
    return int(float(m.group(1).replace(",", "")) * {"K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]) if m else None


def parse(page, url):
    t = html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S))
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t))
    title = re.search(r"<title>([^<]+)", page)
    name = html.unescape(title.group(1)).split(" - ")[0].strip() if title else ""
    g = lambda rx: (re.search(rx, t) or [None, None])[1]
    about = g(r"It operates as (?:an? |the )?([^.]{8,240}?) ?\.")
    km = g(r"Key Metrics (.{0,600})") or ""
    stage = (re.search(r"Stage (" + STAGES + r")\b", km) or re.search(r" is an? (" + STAGES + r") company", t, re.I) or [None, None])[1]
    if re.search(r" is an? unfunded company", t, re.I): stage = "Unfunded"
    tot = re.search(r"Total Funding (\$[\d.,]+[KMB])(?: in (\d+) rounds?)?", km)
    latest = re.search(r"Latest Funding Round ((?:" + STAGES + r")[^,]{0,20}), ([A-Z][a-z]{2} \d{1,2}, \d{4})", km)
    inv = g(r"has raised [^.]{0,40}? in funding from ([^.,]{3,120}?)(?: ,| \.|, with)")
    emp = re.search(r"Employee Count ([\d,]+)", km)
    return {
        "name": name, "url": url, "stage": stage.title().replace("Pre-S", "Pre-S") if stage else None,
        "raised_usd": _money(tot.group(1)) if tot else None, "rounds": int(tot.group(2)) if tot and tot.group(2) else None,
        "latest_round": latest.group(1).strip() if latest else None, "latest_date": latest.group(2) if latest else None,
        "investors": inv.strip() if inv else None, "founded": int(g(r"Founded Year (\d{4})")) if g(r"Founded Year (\d{4})") else None,
        "hq": g(r"Location ([A-Za-z .\-]+, [A-Za-z .\-]+?) Stage"), "employees": int(emp.group(1).replace(",", "")) if emp else None,
        "about": (about[0].upper() + about[1:]).strip() if about else None,
    }


def _match(org, rec):
    a, b = _norm(_clean_name(org)), _norm(rec.get("name"))
    if not a or not b: return False
    short, long_ = sorted((a, b), key=len)
    return a == b or (len(short) >= 6 and long_.startswith(short))


def lookup(orgs, log=print, limit=150):
    import funding
    cache = load()
    todo = [o for o in dict.fromkeys(orgs) if funding.norm(o) not in cache][:limit]
    log(f"Tracxn: {len(todo)} companies to look up")
    hits = blocked = 0
    for i, o in enumerate(todo):
        rec = {"miss": True}
        try:
            cands = _search(_clean_name(o))
            if not cands:
                blocked += 1
            best = None
            for u in cands[:3]:
                r = parse(_get(u), u)
                if not _match(o, r):
                    continue
                if best is None or ("India" in (r.get("hq") or "") and "India" not in (best.get("hq") or "")):
                    best = r
                if "India" in (r.get("hq") or ""):
                    break
                time.sleep(1.0)
            if best:
                rec = best; hits += 1; blocked = 0
        except Exception as e:
            log(f"  {o}: {str(e)[:70]}")
            rec = None   # network problem: do not record a miss, retry next time
        if blocked >= 8:
            log("  search engine is returning nothing (rate limit): stopping, will resume next run"); break
        if rec is not None and not (rec.get("miss") and not cands):
            cache[funding.norm(o)] = rec
        if i % 15 == 14:
            F.write_text(json.dumps(cache), encoding="utf-8"); log(f"  {i + 1}/{len(todo)} looked up, {hits} found")
        time.sleep(random.uniform(2.0, 3.5))
    F.write_text(json.dumps(cache), encoding="utf-8")
    log(f"Tracxn: found {hits} of {len(todo)}")
    return cache


def apply(jobs):
    """Attach funding stage, amount, investors and the company one-liner to each job."""
    import funding
    cache = load()
    for j in jobs:
        r = cache.get(funding.norm(j["organization"]))
        if not r or r.get("miss"):
            continue
        j["funding"] = {k: r.get(k) for k in ("stage", "raised_usd", "rounds", "latest_round", "latest_date", "investors", "url")}
        if r.get("about"): j["about"] = r["about"]
        if r.get("raised_usd") and r["raised_usd"] > (j.get("raised_usd") or 0):
            j["raised_usd"] = r["raised_usd"]; j["funding_source"] = "Tracxn"
        if r.get("founded") and not j.get("org_founded"): j["org_founded"] = r["founded"]
        if r.get("employees") and j.get("headcount_n") is None:
            j["headcount_n"] = r["employees"]; j["headcount"] = f"{r['employees']:,}"


if __name__ == "__main__":
    import pipeline
    d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
    lookup([j["organization"] for j in d["jobs"]], limit=int(sys.argv[1]) if len(sys.argv) > 1 else 400)
    pipeline.rescore()
