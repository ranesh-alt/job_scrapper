"""Add jobs from the extra boards (Cutshort, Naukri ₹25L+ bands) to the current results without a full re-scrape.
Same rules as the main pipeline: classify -> score -> sector -> pay model -> fit gate, then rescore. Benchmark gates the result.
Run:  python extra_boards.py            (both boards)
      python extra_boards.py cutshort   (one board)
"""
import json, sys, time
import collector, paymodel, sector, pipeline

FETCH_ONLY = "--fetch-only" in sys.argv


def _raw(b):
    """Use a fetch from the last 3 hours if there is one (so fetching can run while another stage holds the results file)."""
    f = pipeline.CACHE / f"{b}_raw.json"
    if f.exists() and time.time() - f.stat().st_mtime < 3 * 3600 and not FETCH_ONLY:
        return json.loads(f.read_text(encoding="utf-8"))
    raw = __import__(b).fetch(print)
    f.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return raw


boards = [a for a in sys.argv[1:] if not a.startswith("-")] or ["cutshort", "naukri"]
if FETCH_ONLY:
    for b in boards: print(b, len(_raw(b)), "fetched")
    sys.exit()
d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
have = {j.get("id") for j in d["jobs"]}
have_key = {(j["title"].lower().strip(), j["organization"].lower().strip()) for j in d["jobs"]}
new, why = [], {}
for b in boards:
    raw = _raw(b)
    for j in raw:
        if j["id"] in have or (j["title"].lower().strip(), j["organization"].lower().strip()) in have_key:
            continue
        ok, r, j = collector.classify(j)
        if not ok:
            why[r.split(" (")[0][:60]] = why.get(r.split(" (")[0][:60], 0) + 1; continue
        collector.score(j)
        j["sectors"] = sector.classify(j.get("tagline"), j["organization"])
        new.append(j); have.add(j["id"]); have_key.add((j["title"].lower().strip(), j["organization"].lower().strip()))
paymodel.annotate(new, paymodel.load())
print(f"new jobs passing the role/company/city/age rules: {len(new)}")
print("top drop reasons:", sorted(why.items(), key=lambda x: -x[1])[:10])
d["jobs"] += new
d.setdefault("sources_extra", sorted(set(d.get("sources_extra", []) + boards)))
pipeline.OUT.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
pipeline.rescore()
