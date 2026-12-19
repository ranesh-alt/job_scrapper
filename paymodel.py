"""Pay confidence: how sure are we that a job pays >= the user's ideal comp (15 / 20 / 25 / 30 LPA)?

  * Pay listed in the posting  -> the confidence is arithmetic, not a guess:
        floor >= ideal -> 100%;  ceiling < ideal -> 0%;  range straddles -> share of the range above ideal (uniform).
  * Pay NOT listed             -> a logistic model per threshold, trained on India listings that DO disclose rupee pay
        (Wellfound crawl, YC, company boards, LinkedIn, API). Features available for every job: job profile + title words,
        experience asked, company size, funding badges, sector, city, remote. Honest 5-fold CV metrics go to cache/paymodel.json.
Caveat shown in the UI: companies that publish pay are not a random sample, so unlisted-pay confidence is an estimate.
"""
import json, math, re
from pathlib import Path
import numpy as np
import collector, sector

CACHE = Path(__file__).parent / "cache"
THRESHOLDS = [15, 20, 25, 30]
WORDS = ["manager", "lead", "head", "founding", "associate", "executive", "analyst", "chief of staff", "founder", "senior", "growth",
         "product", "partnership", "sales", "operations", "strategy", "marketing", "business development", "program", "brand", "key account", "gtm"]
CITIES = ["Bengaluru", "Mumbai", "Delhi NCR", "Hyderabad", "Chennai", "Kolkata", "Pune", "Ahmedabad"]
PROFILE_NAMES = ["Founder's Office / CoS", "Strategy", "Product Manager", "Program / Business Ops", "Growth", "Performance Marketing", "Brand Marketing",
                 "GTM", "Partnerships", "Key Account Mgmt", "Enterprise Sales", "Business Development"]   # frozen: the saved model was trained on these columns
SECTOR_NAMES = ["Fintech", "SaaS / B2B software", "E-commerce / D2C", "Healthtech", "AI"]


def _size(j):
    n = j.get("headcount_n")
    if n is None:
        m = re.match(r"(\d+)", str(j.get("headcount") or "").replace(",", ""))
        n = int(m.group(1)) if m else None
    return n


def feats(j):
    t = (j.get("title") or "").lower()
    f = [1.0 if w in t else 0.0 for w in WORDS]
    profs = ["Founder's Office / CoS" if p in ("Founder's Office", "Chief of Staff") else p for p, _ in collector.profiles_of(j.get("title"))]
    f += [1.0 if p in profs else 0.0 for p in PROFILE_NAMES]
    e = j.get("exp_min")
    f += [float(e or 0), 1.0 if e is None else 0.0]
    n = _size(j)
    f += [math.log10(n + 1) if n else 0.0, 1.0 if n is None else 0.0]
    b = j.get("wf_badges") or []
    f += [1.0 if "Top Investors" in b else 0.0, 1.0 if "Recently Funded" in b else 0.0, 1.0 if "Early Stage" in b else 0.0, 1.0 if j.get("source") == "ycombinator" else 0.0]
    locs = " ".join(collector.norm_locs(j.get("locations_normalized") or []))
    f += [1.0 if c in locs else 0.0 for c in CITIES]
    f += [1.0 if "emote" in (j.get("ai_work_arrangement") or "") else 0.0]
    sec = j.get("sectors") or sector.classify(j.get("tagline"), j.get("org_industry"))
    f += [1.0 if s in sec else 0.0 for s in SECTOR_NAMES]
    return f


def labelled(jobs):
    X, mids, seen = [], [], set()
    for j in jobs:
        t = j.get("ctc") or ""
        if not t or "$" in t or re.search(r"€|£", t) or not re.search(r"₹|inr|lpa|lakh|\d\s?l\b", t, re.I):
            continue
        lo, hi = collector.parse_pay(t)
        if hi is None or hi > 200:
            continue
        key = (j.get("id"), t)
        if key in seen:
            continue
        seen.add(key)
        X.append(feats(j)); mids.append((lo + hi) / 2 if lo else hi)
    return np.array(X), np.array(mids)


def _fit(X, y, l2=3.0, iters=700, lr=0.1):
    mu, sd = X.mean(0), X.std(0) + 1e-6
    Z = (X - mu) / sd
    w, b = np.zeros(Z.shape[1]), 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-(Z @ w + b)))
        w -= lr * (Z.T @ (p - y) / len(y) + l2 * w / len(y)); b -= lr * float((p - y).mean())
    return {"w": w.tolist(), "b": b, "mu": mu.tolist(), "sd": sd.tolist()}


def _prob(m, X):
    Z = (np.array(X) - np.array(m["mu"])) / np.array(m["sd"])
    return 1 / (1 + np.exp(-(Z @ np.array(m["w"]) + m["b"])))


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def _platt(p, y):
    """Calibrate raw model scores on the out-of-fold predictions: p' = sigmoid(a*logit(p)+b)."""
    z = _logit(p); a, b = 1.0, 0.0
    for _ in range(400):
        q = 1 / (1 + np.exp(-(a * z + b)))
        a -= 0.05 * float(((q - y) * z).mean()); b -= 0.05 * float((q - y).mean())
    return [a, b]


def _auc(y, p):
    pos, neg = p[y == 1], p[y == 0]
    if not len(pos) or not len(neg):
        return None
    return float(np.mean([(a > b) + 0.5 * (a == b) for a in pos for b in neg]))


def train(jobs, log=print):
    X, mids = labelled(jobs)
    if len(mids) < 40:
        log(f"paymodel: only {len(mids)} labelled rows, too few"); return load()
    rng = np.random.default_rng(7); idx = rng.permutation(len(mids)); folds = np.array_split(idx, 5)
    out = {"models": {}, "metrics": {"n": int(len(mids)), "median_listed_lpa": float(np.median(mids)), "by_threshold": {}}}
    for T in THRESHOLDS:
        y = (mids >= T).astype(float)
        if y.sum() < 5 or (1 - y).sum() < 5:
            continue
        oof = np.zeros(len(y))
        for f in folds:
            tr = np.setdiff1d(idx, f); oof[f] = _prob(_fit(X[tr], y[tr]), X[f])
        conf = (oof >= 0.7) | (oof <= 0.3)
        m = _fit(X, y); m["cal"] = _platt(oof, y)
        out["models"][str(T)] = m
        out["metrics"]["by_threshold"][str(T)] = {
            "share_at_or_above": round(float(y.mean()), 3), "cv_auc": round(_auc(y, oof) or 0, 3),
            "cv_accuracy": round(float(((oof >= 0.5) == (y == 1)).mean()), 3), "baseline_accuracy": round(float(max(y.mean(), 1 - y.mean())), 3),
            "accuracy_when_confident(p<=30% or >=70%)": round(float(((oof[conf] >= 0.5) == (y[conf] == 1)).mean()), 3) if conf.any() else None,
            "share_confident": round(float(conf.mean()), 3)}
    (CACHE / "paymodel.json").write_text(json.dumps(out), encoding="utf-8")
    log("paymodel: " + json.dumps(out["metrics"]))
    return out


def load():
    f = CACHE / "paymodel.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def valid_pay(t):
    t = (t or "").strip()
    return bool(t) and len(t) <= 70 and not re.search(r"funding|raised|backed|valuation|series [a-e]|revenue|turnover|investment|grant", t, re.I)


def annotate(jobs, model=None, adjust_tier=True):
    """Adds pay_ge = {'15': p, '20': p, ...} (0-1), pay_listed (bool), pay_basis (text) to each job."""
    model = model or load()
    for j in jobs:
        lo, hi = j.get("pay_min_lpa"), j.get("pay_max_lpa")
        if hi is not None and not valid_pay(j.get("ctc")):   # sentence, not a salary: treat as unlisted
            lo = hi = None; j["ctc"] = ""; j["pay_min_lpa"] = j["pay_max_lpa"] = None; j["pay_status"] = "unlisted"
        ge = {}
        if hi is not None:
            for T in THRESHOLDS:
                if lo is not None and lo >= T: ge[str(T)] = 1.0
                elif hi < T: ge[str(T)] = 0.0
                else: ge[str(T)] = round((hi - T) / (hi - lo), 2) if (lo is not None and hi > lo) else 0.5
            j["pay_listed"], j["pay_ge"] = True, ge
            j["pay_basis"] = f"pay listed in the posting: ₹{lo:g}-{hi:g} LPA" if lo is not None and lo != hi else f"pay listed in the posting: ₹{hi:g} LPA"
            continue
        j["pay_listed"] = False
        if not model:
            j["pay_ge"], j["pay_basis"] = {}, "no model yet"; continue
        x = [feats(j)]
        for T, m in model["models"].items():
            p = float(_prob(m, x)[0])
            if m.get("cal"):
                p = float(1 / (1 + np.exp(-(m["cal"][0] * _logit(p) + m["cal"][1]))))
            ge[T] = round(min(0.9, max(0.05, p)), 2)   # without listed pay we never claim certainty
        j["pay_ge"] = ge
        mt = model["metrics"]["by_threshold"].get("20", {})
        j["pay_basis"] = (f"estimated from job profile ({j.get('profile')}), experience, company size/funding, sector and city; model trained on "
                          f"{model['metrics']['n']} India listings that disclose pay (CV AUC {mt.get('cv_auc')} at 20L)")
        if adjust_tier and "score" in j and "20" in ge:   # fold the estimate into the capacity-to-pay tier
            j["score"] += 2 if ge["20"] >= 0.65 else (-1 if ge["20"] <= 0.35 else 0)
            j["tier"] = "A" if j["score"] >= 4 else "B" if j["score"] >= 2 else "C"
    return jobs
