"""Read the Tracxn pages whose addresses were already found (cache/tracxn_urls.json: {org: [urls]}) into cache/tracxn.json."""
import json, time
import tracxn, funding
urls = json.load(open("cache/tracxn_urls.json", encoding="utf-8"))
cache = tracxn.load(); hit = 0; strikes = 0
for i, (org, us) in enumerate(urls.items()):
    k = funding.norm(org)
    if k in cache and not cache[k].get("miss"):
        continue
    best = None; failed = False
    for u in us[:3]:
        r = None
        for attempt in (1, 2):
            try:
                r = tracxn.parse(tracxn._get(u), u); strikes = 0; break
            except Exception as e:
                if "429" in str(e) and attempt == 1:
                    time.sleep(120); continue
                print("  err", org, str(e)[:50], flush=True); strikes += ("429" in str(e)); break
        if strikes >= 3:
            break
        if r is None:
            failed = True; continue
        if tracxn._match(org, r) and (best is None or ("India" in (r.get("hq") or "") and "India" not in (best.get("hq") or ""))):
            best = r
            if "India" in (r.get("hq") or ""): break
        time.sleep(4.5)
    if best:
        cache[k] = best; hit += 1
    elif us and not failed:
        cache[k] = {"miss": True}
    if strikes >= 3:
        print('rate limited: stopping, run again later', flush=True); break
    if i % 20 == 19:
        tracxn.F.write_text(json.dumps(cache), encoding="utf-8"); print(f"  {i + 1}/{len(urls)} read, {hit} new matches", flush=True)
tracxn.F.write_text(json.dumps(cache), encoding="utf-8")
print(f"tracxn pages read: {hit} new matches; cache now {sum(1 for v in cache.values() if not v.get('miss'))} companies")
