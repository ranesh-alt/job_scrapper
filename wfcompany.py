"""Company profile from public Wellfound company pages (plain HTTP): one-line pitch, product description, market tags,
funding rounds (type, amount, date) and total raised.  Cache: cache/wf_company.json {funding.norm(org): {...} | {"miss": true}}
Run:  python wfcompany.py [max_companies]
"""
import json, re, sys, time
from datetime import datetime, timezone
from pathlib import Path
import collector

CACHE = Path(__file__).parent / "cache"
F = CACHE / "wf_company.json"
ROUND_NAMES = {"SEED": "Seed", "PRE_SEED": "Pre-seed", "SERIES_A": "Series A", "SERIES_B": "Series B", "SERIES_C": "Series C", "SERIES_D": "Series D",
               "SERIES_E": "Series E", "SERIES_F": "Series F", "ANGEL": "Angel", "DEBT": "Debt", "GRANT": "Grant", "IPO": "IPO", "ACQUIRED": "Acquired"}


def load():
    return json.loads(F.read_text(encoding="utf-8")) if F.exists() else {}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(private|pvt\.?|limited|ltd\.?|inc\.?|technologies|labs?|ai|\.com|\.ai|\.io)\b", " ", (s or "").lower()))


def fetch(slug):
    b = collector._get(f"https://wellfound.com/company/{slug}")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', b or "", re.S)
    if not m:
        return None
    st = json.loads(m.group(1))["props"]["pageProps"]["apolloState"]["data"]
    su = next((x for k, x in st.items() if k.startswith("Startup:") and isinstance(x, dict) and x.get("slug") == slug), None) or \
         next((x for k, x in st.items() if k.startswith("Startup:") and isinstance(x, dict)), None)
    if not su:
        return None
    ref = lambda r: st.get(r.get("__ref"), {}) if isinstance(r, dict) else {}
    rounds = []
    for e in ((su.get("startupRounds") or {}).get("edges") or []):
        r = ref(e.get("node") or {})
        ts = r.get("closedAt") or r.get("announcedAt")
        date = None
        try:
            date = (datetime.fromtimestamp(ts, timezone.utc).strftime("%b %Y") if isinstance(ts, (int, float)) else str(ts)[:10]) if ts else None
        except Exception:
            pass
        typ = str(r.get("roundType") or "")
        rounds.append({"type": ROUND_NAMES.get(typ.upper(), typ.replace("_", " ").title()) or None,
                       "usd": int(float(r.get("raisedAmount") or r.get("amountRaised") or 0)) or None, "date": date, "_ts": ts if isinstance(ts, (int, float)) else 0})
    rounds.sort(key=lambda r: r["_ts"] or 0, reverse=True)
    for r in rounds: r.pop("_ts", None)
    markets = [ref(t).get("displayName") or ref(t).get("name") for t in (su.get("marketTaggings") or [])]
    return {"name": su.get("name"), "slug": su.get("slug"), "pitch": (su.get("highConcept") or "").strip() or None,
            "product": re.sub(r"\s+", " ", su.get("productDescription") or "").strip()[:600] or None,
            "markets": [m for m in markets if m][:5], "raised_usd": int(float(su.get("totalRaisedAmount") or 0)) or None,
            "size": su.get("companySize"), "rounds": rounds[:6], "website": su.get("companyUrl"), "url": f"https://wellfound.com/company/{su.get('slug')}"}


def lookup(orgs, log=print, limit=300):
    import funding, targets
    cache = load()
    uni = json.loads((CACHE / "universe.json").read_text(encoding="utf-8")) if (CACHE / "universe.json").exists() else {}
    todo = [o for o in dict.fromkeys(orgs) if funding.norm(o) not in cache][:limit]
    log(f"Wellfound company profiles: {len(todo)} to look up")
    hits = 0
    for i, o in enumerate(todo):
        k = funding.norm(o); name = re.sub(r"\s*[-–|(:].*$", "", o).strip() or o
        slugs = []
        u = uni.get(k) or {}
        if u.get("wf_url"): slugs.append(u["wf_url"].rstrip("/").split("/")[-1])
        slugs += [s for s in targets._slugs(name)[:2] if s not in slugs]
        rec = {"miss": True}
        for sl in slugs[:3]:
            try:
                r = fetch(sl)
            except Exception:
                r = None
            if r and (_norm(r["name"]) == _norm(name) or sl == (u.get("wf_url") or "").rstrip("/").split("/")[-1]):
                rec = r; hits += 1; break
            time.sleep(1.5)
        cache[k] = rec
        if i % 20 == 19:
            F.write_text(json.dumps(cache), encoding="utf-8"); log(f"  {i + 1}/{len(todo)} looked up, {hits} found")
        time.sleep(1.5)
    F.write_text(json.dumps(cache), encoding="utf-8")
    log(f"Wellfound company profiles: found {hits} of {len(todo)}")
    return cache


def apply(jobs):
    import funding
    cache = load()
    for j in jobs:
        r = cache.get(funding.norm(j["organization"]))
        if not r or r.get("miss"):
            continue
        if r.get("pitch") and not j.get("about"): j["about"] = r["pitch"]
        if r.get("product"): j["about_long"] = r["product"]
        if r.get("markets"): j["markets"] = r["markets"]
        if r.get("website"): j["website"] = r["website"]
        last = next((x for x in r.get("rounds") or [] if x.get("type")), None)
        if (r.get("raised_usd") or last) and not (j.get("funding") or {}).get("stage"):
            j["funding"] = {"stage": last["type"] if last else None, "raised_usd": r.get("raised_usd"), "rounds": len(r.get("rounds") or []) or None,
                            "latest_round": last["type"] if last else None, "latest_date": last.get("date") if last else None,
                            "latest_usd": last.get("usd") if last else None, "investors": None, "url": r.get("url"), "source": "Wellfound"}
        if r.get("raised_usd") and r["raised_usd"] > (j.get("raised_usd") or 0):
            j["raised_usd"] = r["raised_usd"]


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].isdigit():
        print(json.dumps(fetch(sys.argv[1]), indent=1, ensure_ascii=False)); sys.exit()
    import pipeline
    d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
    lookup([j["organization"] for j in d["jobs"]], limit=int(sys.argv[1]) if len(sys.argv) > 1 else 400)
