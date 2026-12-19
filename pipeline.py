"""Full pipeline: scrape -> filter -> enrich -> merge into history -> cache/jobs.json.
Used by the UI Refresh button and by the scheduled task (scheduled_run.py)."""
import json, re, time, threading
from datetime import datetime, timezone
from pathlib import Path
import collector

ROOT = Path(__file__).parent
CACHE = ROOT / "cache"
OUT = CACHE / "jobs.json"
HISTORY = CACHE / "history.json"
KEEP_DAYS_NOT_SEEN = 2
PROGRESS = {"running": False, "step": "", "log": [], "started": None, "finished": None, "error": None}
_LOCK = threading.Lock()


def log(msg):
    PROGRESS["log"] = (PROGRESS["log"] + [f"{datetime.now().strftime('%H:%M:%S')} {msg}"])[-60:]
    PROGRESS["step"] = msg
    print(msg, flush=True)


def _json(p, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


TARGET_BATCH = 40   # target companies swept per run (rotating window)
FIT_LPA = 22   # "core" = verified startup AND evidence it can pay at least this much


def fit_gate(j):
    """Core fit = (1) company verified as a startup of the right size AND (2) evidence of high pay capacity.
    Everything else is kept but hidden by default, with the reason, so nothing is silently lost."""
    why = []
    hc = j.get("headcount_n")
    known = j.get("in_universe") or j["source"] in ("wellfound", "ycombinator")   # a company job board alone does not prove "startup" (Paytm, InMobi have one)
    if hc is not None and hc > 1000:
        why.append("company larger than 1,000 people")
    elif not known and hc is None:
        why.append("company size and startup status not verified yet")
    if j.get("org_founded") and j["org_founded"] < 2005 and not j.get("in_universe"):
        why.append(f"not a new-age startup (founded {j['org_founded']})")
    if (j.get("org_type") or "") and re.search(r"public|government", j["org_type"], re.I):
        why.append(f"not a startup ({j['org_type']})")
    # pay: jobs whose listed pay tops out below the benchmark are already dropped by collector.classify; no estimates are used any more
    return ("lower" if why else "core"), "; ".join(why)


LOCKFILE = CACHE / "run.lock"


def _file_lock():
    """Cross-process guard so the scheduled task and the UI button never scrape at the same time."""
    CACHE.mkdir(exist_ok=True)
    if LOCKFILE.exists() and time.time() - LOCKFILE.stat().st_mtime < 45 * 60:
        return False
    LOCKFILE.write_text(str(time.time()))
    return True


def run_all(use_linkedin=True, deep=False):
    if not _LOCK.acquire(blocking=False):
        raise RuntimeError("a run is already in progress")
    if not _file_lock():
        _LOCK.release()
        raise RuntimeError("a run is already in progress (lock file < 45 min old: rm cache/run.lock if no run is active)")
    try:
        PROGRESS.update(running=True, started=datetime.now(timezone.utc).isoformat(), finished=None, error=None, log=[])
        t0 = time.time(); CACHE.mkdir(exist_ok=True)
        import benchmark
        broken = benchmark.golden()
        if broken:   # a rule regression must stop the run before anything is published
            raise RuntimeError("benchmark: " + "; ".join(broken[:5]))
        log("Scraping Wellfound + Y Combinator ...")
        raw, errors = collector.scrape_wf_yc(log)
        n_wf_yc = len(raw)
        li_raw, li_enriched = [], (0, 0)
        if use_linkedin:
            try:
                import linkedin
                log("Scraping LinkedIn public search (headless Edge) ...")
                li_raw, li_err = linkedin.search(log)
                errors.update({f"linkedin/{k}": v for k, v in li_err.items()})
                p_raw, p_err = linkedin.search_profiles(log, 14 if deep else 2)   # deeper, profile-specific queries (rotating)
                errors.update({f"linkedin-profile/{k}": v for k, v in p_err.items()})
                _ids = {j["id"] for j in li_raw}
                li_raw += [j for j in p_raw if j["id"] not in _ids]
                # stage A: cheap filters (title / city / age / agency) -> stage B: company size -> stage C: job page
                cands = [j for j in li_raw if collector.classify(dict(j))[0]]
                cands.sort(key=lambda j: j["date_posted"] or "", reverse=True)
                log(f"LinkedIn: {len(li_raw)} cards, {len(cands)} pass title/city/age/agency filters")
                n_hc = linkedin.enrich_companies(cands, log, 600 if deep else 150)
                cands = [j for j in cands if collector.classify(dict(j))[0]]   # drops >1000-employee companies
                log(f"LinkedIn: {len(cands)} left after company-size check; reading job pages")
                n_det = linkedin.enrich_details(cands, log, 300 if deep else 100)
                linkedin._apply_cache(li_raw)
                li_enriched = (n_det, n_hc)
                import targets
                if targets.names():   # company-by-company sweep over the Mesa list (rotating window, then same enrichment)
                    t_raw, t_err = linkedin.search_targets(targets.names(), log, TARGET_BATCH)
                    errors.update({f"target/{k}": v for k, v in t_err.items()})
                    seen_ids = {j["id"] for j in li_raw}
                    t_new = [j for j in t_raw if j["id"] not in seen_ids]
                    li_raw += t_new
                    t_c = [j for j in t_new if collector.classify(dict(j))[0]]
                    if t_c:
                        linkedin.enrich_companies(t_c, log, 150)
                        t_c = [j for j in t_c if collector.classify(dict(j))[0]]
                        linkedin.enrich_details(t_c, log, 80)
                    linkedin._apply_cache(li_raw)
                    log(f"target sweep added {len(t_new)} LinkedIn jobs ({len(t_c)} pass filters)")
            except Exception as e:
                errors["linkedin"] = str(e)[:200]; log(f"LinkedIn failed: {e}")
        api = _json(CACHE / "api_raw.json", {"jobs": []})
        ats_raw = []
        try:
            import ats
            log("Reading company job boards (Greenhouse / Lever / Ashby) ...")
            ats_raw = ats.fetch_jobs(log)
        except Exception as e:
            errors["ats"] = str(e)[:200]; log(f"company boards failed: {e}")
        extra_raw = []
        for mod in ("cutshort", "naukri"):   # additional job boards; each is optional and never breaks the run
            try:
                m = __import__(mod)
                log(f"Scraping {mod} ...")
                extra_raw += m.fetch(log)
            except ModuleNotFoundError:
                pass
            except Exception as e:
                errors[mod] = str(e)[:200]; log(f"{mod} failed: {e}")
        allraw = raw + li_raw + api["jobs"] + ats_raw + extra_raw
        # cross-fill headcount by company name (LinkedIn cards have none; Wellfound/API do)
        hc = {}
        for j in allraw:
            n = j.get("headcount_n")
            if n is None and j.get("_size_bucket"):
                m = re.search(r"SIZE_(\d+)", j["_size_bucket"]); n = int(m.group(1)) if m else None
            if n is not None:
                hc[(j["organization"] or "").lower().strip()] = n
        for j in allraw:
            if j.get("headcount_n") is None and (j["organization"] or "").lower().strip() in hc:
                j["headcount_n"] = hc[(j["organization"] or "").lower().strip()]
        # company text for sector tagging: taglines (Wellfound/YC), LinkedIn industry, YC dataset
        import sector, funding as _f
        meta = {}
        for j in allraw:
            k = _f.norm(j["organization"])
            t = " ".join(x for x in (j.get("tagline"), j.get("org_industry")) if x)
            if t:
                meta[k] = (meta.get(k, "") + " " + t).strip()
        try:
            for c in json.loads((CACHE / "yc_oss.json").read_text(encoding="utf-8")):
                meta[_f.norm(c["name"])] = ((meta.get(_f.norm(c["name"]), "") + " " + (c.get("one_liner") or "") + " " + (c.get("industry") or "")).strip())
            for url, v in _json(CACHE / "li_company.json", {}).items():
                if v.get("industry"):
                    kk = _f.norm(url.rstrip("/").split("/")[-1].replace("-", " "))
                    meta[kk] = (meta.get(kk, "") + " " + v["industry"]).strip()
        except Exception:
            pass
        # join with the startup universe (Wellfound/YC/Inc42 lists): badges, YC batch, size, "known startup" status
        uni = _json(CACHE / "universe.json", {})
        for j in allraw:
            u = uni.get(_f.norm(j["organization"]))
            if not u:
                continue
            if "wellfound" in u["sources"] or "yc" in u["sources"] or "inc42" in u["sources"]:
                j["in_universe"] = True
            if u.get("badges") and not j.get("wf_badges"):
                j["wf_badges"] = u["badges"]
            if u.get("yc_batch"):
                j["yc_batch"] = u["yc_batch"]
            if j.get("headcount_n") is None and u.get("size"):
                m = re.search(r"\d+", str(u["size"]).replace(",", ""))
                if m:
                    j["headcount_n"] = int(m.group())
        import targets
        for j in allraw:
            t = targets.match(j["organization"])
            if t:
                j["target"] = True
                ev = targets.evidence(j["organization"])
                if ev.get("headcount") and j.get("headcount_n") is None: j["headcount_n"] = ev["headcount"]
                if ev.get("raised") and ev["raised"] > (j.get("raised_usd") or 0): j["raised_usd"] = ev["raised"]
                for a, b in (("type", "org_type"), ("founded", "org_founded"), ("industry", "org_industry")):
                    if ev.get(a) and not j.get(b): j[b] = ev[a]
        wff = _json(CACHE / "wf_funding.json", {})
        for j in allraw:
            w = wff.get(_f.norm(j["organization"]))
            if w and w.get("raised"):
                j["raised_usd"] = w["raised"]
            if w and w.get("size"):   # a Wellfound company page = verified startup with a size bucket
                j["in_universe"] = True
                m = re.search(r"SIZE_(\d+)", w["size"])
                if m and j.get("headcount_n") is None: j["headcount_n"] = int(m.group(1))
        log("Filtering ...")
        import funding
        funded = funding.load(log)
        kept, excluded = collector.process(allraw, funded)
        for j in kept:
            j["sectors"] = sector.classify(meta.get(_f.norm(j["organization"])), j["organization"] if not meta.get(_f.norm(j["organization"])) else "")
        try:
            import paymodel
            wf_all = list(_json(CACHE / "wf_listings.json", {}).values())
            model = paymodel.train(wf_all + raw + ats_raw + li_raw + api["jobs"], log) or paymodel.load()
            paymodel.annotate(kept, model)
        except Exception as e:
            errors["paymodel"] = str(e)[:200]; log(f"pay model failed: {e}")
        for j in kept:
            j["fit"], j["fit_reason"] = fit_gate(j)
        try:   # second verification source for companies LinkedIn/Wellfound could not verify (bounded per run)
            import ambitionbox
            unv = [j["organization"] for j in kept if "not verified" in j["fit_reason"]]
            if unv:
                log("Verifying companies on AmbitionBox ...")
                ambitionbox.lookup(unv, log, limit=150 if deep else 60)
                ambitionbox.apply(kept)
                still = []
                for j in kept:   # the new size / founding-year facts can disqualify a company: drop those, don't fail the run
                    ok, why, _ = collector.classify(j)
                    if ok:
                        j["fit"], j["fit_reason"] = fit_gate(j); still.append(j)
                    else:
                        excluded.append({"title": j["title"], "organization": j["organization"], "source": j["source"], "url": j["url"], "reason": why})
                kept[:] = still
        except Exception as e:
            errors["ambitionbox"] = str(e)[:200]; log(f"AmbitionBox failed: {e}")
        now = datetime.now(timezone.utc)
        hist = {k: v for k, v in _json(HISTORY, {}).items() if v.get("pay_ge") is not None and "fit" in v}   # drop entries written by older code
        for j in kept:  # history: first_seen / repost detection
            k = f"{(j['organization'] or '').lower().strip()}|{(j['title'] or '').lower().strip()}"
            h = hist.get(k)
            if h:
                j["first_seen"] = h["first_seen"]
                if j["date_posted"] and h["date_posted"] and j["date_posted"][:10] > h["date_posted"][:10] and (
                        datetime.fromisoformat(j["date_posted"]) - datetime.fromisoformat(h["date_posted"])).days >= 2:
                    j["flags"].append("Repost"); j["reposted"] = True
            else:
                j["first_seen"] = now.isoformat()
            j["new"] = j["first_seen"] >= (PROGRESS["started"] or "")
            hist[k] = {**j, "last_seen": now.isoformat()}
        live_keys = {f"{(j['organization'] or '').lower().strip()}|{(j['title'] or '').lower().strip()}" for j in kept}
        carried = []
        for k, h in hist.items():  # jobs from earlier runs that are still inside the 10-day window
            if k in live_keys:
                continue
            seen = (now - datetime.fromisoformat(h["last_seen"])).total_seconds() / 86400
            if h["date_posted"]:
                age = (now - datetime.fromisoformat(h["date_posted"]).replace(tzinfo=timezone.utc)).total_seconds() / 86400
            else:
                age = 99
            if age <= collector.MAX_AGE_DAYS and seen <= KEEP_DAYS_NOT_SEEN and collector.classify(dict(h))[0]:   # carried jobs must still pass today's rules
                h = dict(h); h["age_days"] = round(age, 1); h["new"] = False; h["carried"] = True
                carried.append(h)
        hist = {k: v for k, v in hist.items() if (now - datetime.fromisoformat(v["last_seen"])).days <= 30}
        HISTORY.write_text(json.dumps(hist), encoding="utf-8")
        jobs = sorted(kept + carried, key=lambda j: j["date_posted"] or "", reverse=True)          # newest first ...
        jobs.sort(key=lambda j: ({"A": 0, "B": 1, "C": 2}.get(j.get("tier"), 3), -(j.get("score") or 0)))   # ... then strongest pay-capacity first (stable)
        by_src = {}
        for j in jobs:
            by_src[j["source"]] = by_src.get(j["source"], 0) + 1
        out = {"fetched_at": now.isoformat(), "jobs": jobs, "excluded": excluded, "raw_count": len(allraw), "counts": by_src,
               "errors": errors, "seconds": round(time.time() - t0, 1),
               "scraped": {"wellfound+ycombinator": n_wf_yc, "linkedin": len(li_raw), "fantastic_api_cached": len(api["jobs"]), "company_boards": len(ats_raw)},
               "paymodel": (model or {}).get("metrics") if "model" in dir() else None,
               "thresholds": [15, 20, 25, 30], "fit_counts": {"core": sum(1 for j in jobs if j.get("fit") == "core"), "lower": sum(1 for j in jobs if j.get("fit") == "lower")},
               "linkedin_enriched": {"details": li_enriched[0], "companies_with_headcount": li_enriched[1]},
               "api_fetched_at": api.get("fetched_at")}
        violations = benchmark.check(jobs, fit_gate)
        if violations:   # never publish a result that breaks the standard: keep the previous file and park this one for inspection
            (CACHE / "jobs_rejected.json").write_text(json.dumps({"violations": violations, "run": out}), encoding="utf-8")
            log(f"BENCHMARK FAILED ({len(violations)} violations, e.g. {violations[0]}): previous results kept")
            raise RuntimeError(f"benchmark failed: {violations[0]}")
        out["benchmark"] = {"checked": len(jobs), "violations": 0, "golden_rules": len(benchmark.GOLDEN)}
        OUT.write_text(json.dumps(out), encoding="utf-8")
        log(f"Done: {len(jobs)} jobs kept ({by_src}) of {len(allraw)} scraped in {out['seconds']}s")
        try:   # company profiles for new companies: Wellfound (pitch, rounds), then Tracxn (stage, investors) - both bounded per run
            import wfcompany, tracxn
            orgs = [j["organization"] for j in jobs]
            wfcompany.lookup(orgs, log, limit=300 if deep else 80)
            tracxn.lookup(orgs, log, limit=120 if deep else 30)
        except Exception as e:
            errors["company-profiles"] = str(e)[:200]; log(f"company profiles failed: {e}")
        try:   # apply all company evidence (AmbitionBox, hand-checked funding, target list) the same way --rescore does
            rescore(); out = json.loads(OUT.read_text(encoding="utf-8")); log(f"after evidence: {out.get('fit_counts')}")
        except Exception as e:
            log(f"rescore after run failed: {e}")
        return out
    except Exception as e:
        PROGRESS["error"] = str(e); raise
    finally:
        PROGRESS.update(running=False, finished=datetime.now(timezone.utc).isoformat())
        LOCKFILE.unlink(missing_ok=True)
        _LOCK.release()


def rescore():
    """Re-apply company evidence (universe, Wellfound funding, Inc42) + scoring + fit gate to the cached results in seconds,
    without scraping. Use after wf_funding.py / universe.py add new evidence."""
    import collector, funding, paymodel, sector
    d = json.loads(OUT.read_text(encoding="utf-8"))
    uni, wff, funded = _json(CACHE / "universe.json", {}), _json(CACHE / "wf_funding.json", {}), funding.load(lambda *_: None)
    man = {k: v for k, v in _json(CACHE / "funding_manual.json", {}).items() if not k.startswith("_")}
    keep, dropped = [], []
    import linkedin
    linkedin._apply_cache(d["jobs"])   # pick up company facts (headcount, type, founded, industry) looked up since the last run
    for modname in ("ambitionbox", "tracxn", "wfcompany"):   # company size, funding stage/rounds, one-line description
        try:
            __import__(modname).apply(d["jobs"])
        except Exception as e:
            print(f"{modname}.apply failed: {e}")
    for j in d["jobs"]:
        if not j.get("about") and j.get("tagline"): j["about"] = j["tagline"]
    for j in d["jobs"]:
        if j.get("pay_ge") is None or not j.get("tier"):
            continue
        k = funding.norm(j["organization"]); u = uni.get(k); w = wff.get(k)
        if u:
            if set(u["sources"]) & {"wellfound", "yc", "inc42"}: j["in_universe"] = True
            if u.get("badges") and not j.get("wf_badges"): j["wf_badges"] = u["badges"]
            if u.get("yc_batch"): j["yc_batch"] = u["yc_batch"]
            if j.get("headcount_n") is None and u.get("size"):
                m = re.search(r"\d+", str(u["size"]).replace(",", ""))
                if m: j["headcount_n"] = int(m.group())
        if w and w.get("raised"): j["raised_usd"] = w["raised"]
        fm = man.get(k)
        if fm and (fm.get("raised_usd") or 0) > (j.get("raised_usd") or 0):
            j["raised_usd"] = fm["raised_usd"]; j["funding_source"] = fm["source"]; j["funding_url"] = fm.get("url")
        if w and w.get("size"):
            j["in_universe"] = True
            m = re.search(r"SIZE_(\d+)", w["size"])
            if m and j.get("headcount_n") is None: j["headcount_n"] = int(m.group(1))
        import targets
        if targets.match(j["organization"]):
            j["target"] = True
            ev = targets.evidence(j["organization"])
            if ev.get("headcount") and j.get("headcount_n") is None: j["headcount_n"] = ev["headcount"]
            if ev.get("raised") and ev["raised"] > (j.get("raised_usd") or 0): j["raised_usd"] = ev["raised"]; j.pop("funding_source", None)
        ok, why, _ = collector.classify(j)      # current title/company rules; also re-parses the CTC into pay_min/max_lpa
        if not ok:
            dropped.append({"title": j["title"], "organization": j["organization"], "source": j["source"], "url": j["url"], "reason": why}); continue
        collector.score(j, funding.match(funded, j["organization"]))
        paymodel.annotate([j], paymodel.load())
        j["fit"], j["fit_reason"] = fit_gate(j)
        keep.append(j)
    keep.sort(key=lambda j: j["date_posted"] or "", reverse=True)
    keep.sort(key=lambda j: ({"A": 0, "B": 1, "C": 2}.get(j.get("tier"), 3), -(j.get("score") or 0)))
    d["jobs"], d["excluded"] = keep, d.get("excluded", []) + dropped
    d["fit_counts"] = {"core": sum(1 for j in keep if j["fit"] == "core"), "lower": sum(1 for j in keep if j["fit"] == "lower")}
    import benchmark
    viol = benchmark.check(keep, fit_gate)
    if viol:
        print("BENCHMARK FAILED, results not written:", viol[:5]); return
    d["benchmark"] = {"checked": len(keep), "violations": 0, "golden_rules": len(benchmark.GOLDEN)}
    OUT.write_text(json.dumps(d), encoding="utf-8")
    print("rescored:", d["fit_counts"], "dropped by current rules:", len(dropped))


if __name__ == "__main__":
    import sys
    if "--rescore" in sys.argv:
        rescore(); sys.exit(0)
    run_all(use_linkedin="--no-linkedin" not in sys.argv, deep="--deep" in sys.argv)
