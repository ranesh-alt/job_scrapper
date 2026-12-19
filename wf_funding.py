"""Funding evidence for Wellfound-listed startups: total money raised (USD) from each company's public Wellfound page.
Resumable, polite (one request every ~3s). Output: cache/wf_funding.json  {normalised name: {"raised": usd, "size": bucket, "slug": ...}}
Run:  python wf_funding.py [max_companies]
"""
import json, re, sys, time
from pathlib import Path
import collector, funding

CACHE = Path(__file__).parent / "cache"


def crawl(log=print, max_companies=800):
    uni = json.loads((CACHE / "universe.json").read_text(encoding="utf-8"))
    f = CACHE / "wf_funding.json"
    out = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    todo = [(k, v) for k, v in uni.items() if v.get("wf_url") and k not in out][:max_companies]
    log(f"wellfound funding lookups: {len(todo)} to do ({len(out)} cached)")
    for i, (k, v) in enumerate(todo):
        try:
            b = collector._get(v["wf_url"])
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', b, re.S)
            st = json.loads(m.group(1))["props"]["pageProps"]["apolloState"]["data"]
            s = next((x for kk, x in st.items() if kk.startswith("Startup:") and isinstance(x, dict)), {})
            out[k] = {"raised": int(float(s.get("totalRaisedAmount") or 0)), "size": s.get("companySize"), "name": v["name"]}
        except Exception as e:
            log(f"  {v['name'][:30]}: {str(e)[:60]}")
            time.sleep(8)
            continue
        if i % 25 == 24:
            f.write_text(json.dumps(out), encoding="utf-8"); log(f"  {i + 1}/{len(todo)}  funded(>=$1M): {sum(1 for x in out.values() if x['raised'] >= 1e6)}")
        time.sleep(2.8)
    f.write_text(json.dumps(out), encoding="utf-8")
    log(f"done: {len(out)} companies, {sum(1 for x in out.values() if x['raised'] >= 2e6)} raised >= $2M")
    return out


if __name__ == "__main__":
    crawl(print, int(sys.argv[1]) if len(sys.argv) > 1 else 800)
