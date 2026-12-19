"""Verify companies of held-out jobs via Wellfound company pages (no LinkedIn needed): size bucket + total raised.
Results go into cache/wf_funding.json (same shape the pipeline already joins). Then re-scores.
Run:  python verify_wellfound.py
"""
import json, re, time
from pathlib import Path
import collector, funding, pipeline, targets

CACHE = Path(__file__).parent / "cache"
f = CACHE / "wf_funding.json"
wff = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
tried_f = CACHE / "wf_tried.json"
tried = set(json.loads(tried_f.read_text(encoding="utf-8"))) if tried_f.exists() else set()
d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
import sys
ALL = "--all" in sys.argv   # also look up funding for verified companies that have no funding evidence yet
orgs = sorted({j["organization"] for j in d["jobs"] if "not verified" in (j.get("fit_reason") or "") or (ALL and not j.get("raised_usd"))})
todo = [o for o in orgs if funding.norm(o) not in wff and funding.norm(o) not in tried]
print(f"{len(orgs)} unverified companies; {len(todo)} to try on Wellfound")
found = 0
for i, o in enumerate(todo):
    k = funding.norm(o)
    name = re.sub(r"\s*[-–|(].*$", "", o).strip() or o          # "Leucine - AI for Pharma" -> "Leucine"
    for sl in targets._slugs(name)[:2]:
        try:
            b = collector._get(f"https://wellfound.com/company/{sl}")
        except Exception:
            b = ""
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', b or "", re.S)
        if m:
            try:
                st = json.loads(m.group(1))["props"]["pageProps"]["apolloState"]["data"]
                su = next((x for kk, x in st.items() if kk.startswith("Startup:") and isinstance(x, dict)), None)
                if su and funding.norm(su.get("name")) in (k, funding.norm(name)):
                    wff[k] = {"raised": int(float(su.get("totalRaisedAmount") or 0)), "size": su.get("companySize"), "name": su.get("name"), "via": "verify"}
                    found += 1; break
            except Exception:
                pass
        time.sleep(2.0)
    tried.add(k)
    if i % 20 == 19:
        print(f"  {i + 1}/{len(todo)} tried, {found} found")
f.write_text(json.dumps(wff), encoding="utf-8")
tried_f.write_text(json.dumps(sorted(tried)), encoding="utf-8")
print(f"verified {found} companies via Wellfound")
pipeline.rescore()
