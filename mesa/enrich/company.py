"""Check 6 (company type + size): who the company is, from the board's own hints plus every cache, and whether it qualifies.

profile(job, ctx)   -> company_profile dict (every key in schema.EVALUATED_FIELDS["company_profile"]; None = not found)
assess(profile, rules) -> (status, detail, notes)
lookup(jobs, ctx)   -> stats; bounded live lookups for companies still missing headcount / funding / description

Nothing here guesses. A value is either read from a page (and carries its source) or it is None.
Rule values (cap, founded year, the two company lists, industries, types, bands, stages) all come from rules.json.
"""
import re
from urllib.parse import unquote

from .. import schema
from . import names, pages

PROFILE_KEYS = ["name", "headcount", "headcount_band", "headcount_source", "founded", "company_type", "industry", "funding_stage", "raised_usd",
                "latest_round", "latest_round_date", "investors", "funding_source", "funding_url", "about", "about_long", "website",
                "on_mesa_list", "scaled_startup", "legacy_or_mnc"]
CACHE_FILES = {"li": "li_company.json", "ab": "ab_company.json", "wf": "wf_company.json", "wff": "wf_funding.json", "tx": "tracxn.json",
               "txu": "tracxn_urls.json", "manual": "funding_manual.json", "uni": "universe.json", "mesa": "target_companies.json",
               "tli": "target_li.json", "twf": "target_wf.json"}
_STORE = {}        # (path, mtime) -> parsed json


# ---------------------------------------------------------------- caches
def _load(ctx, which, default=None):
    p = ctx.cache / CACHE_FILES[which]
    try:
        stamp = (str(p), p.stat().st_mtime_ns)
    except OSError:
        return {} if default is None else default
    if stamp not in _STORE:
        for k in [k for k in _STORE if k[0] == str(p)]:
            del _STORE[k]
        try:
            _STORE[stamp] = schema.read_json(p, {})
        except ValueError:
            ctx.log(f"enrich: cache file {p.name} is not valid JSON, ignored")
            _STORE[stamp] = {}
    return _STORE[stamp]


def _save(ctx, which, data):
    schema.write_json(ctx.cache / CACHE_FILES[which], data)


def _save_added(ctx, which, added):
    """Write new records into a cache file. The file is re-read first, so records another process added meanwhile are kept."""
    if not added:
        return
    p = ctx.cache / CACHE_FILES[which]
    try:
        current = schema.read_json(p, {}) or {}
    except ValueError:
        current = {}
    current.update(added)
    schema.write_json(p, current)


def _hit(rec):
    return isinstance(rec, dict) and rec and not rec.get("miss")


def _first(cache, keys):
    for k in keys:
        if _hit(cache.get(k)):
            return cache[k]
    return None


def li_slug(url):
    m = re.search(r"linkedin\.com/(?:company|school|showcase)/([^/?#]+)", url or "", re.I)
    return unquote(m.group(1)).lower() if m else None


def wf_slug(url):
    m = re.search(r"wellfound\.com/company/([^/?#]+)", url or "", re.I)
    return m.group(1).lower() if m else None


def _derived(ctx, which, tag, build):
    """A lookup table built from one cache file, rebuilt only when that file changes."""
    src = _load(ctx, which)
    p = ctx.cache / CACHE_FILES[which]
    try:
        stamp = (tag, str(p), p.stat().st_mtime_ns)
    except OSError:
        return build(src)
    if stamp not in _STORE:
        for k in [k for k in _STORE if k[:2] == stamp[:2]]:
            del _STORE[k]
        _STORE[stamp] = build(src)
    return _STORE[stamp]


def _li_index(ctx):
    return _derived(ctx, "li", "li-index", lambda li: {li_slug(u): (u, r) for u, r in li.items() if li_slug(u)})


def _mesa_build(db):
    idx = {}
    for c in (db.get("companies") or []) if isinstance(db, dict) else []:
        idx[c["key"]] = c
        for a in c.get("aliases") or []:
            idx.setdefault(names.key(a), c)
    return idx


def _mesa_index(ctx):
    return _derived(ctx, "mesa", "mesa-index", _mesa_build)


def mesa_entry(name, ctx):
    """The row of Mesa's own company list this company is, or None. Exact normalised name or alias, as v1 did ('Zepto' is not 'Zeptonow Foods')."""
    idx = _mesa_index(ctx)
    for k in (names.key(name), names.key(names.primary(name))):
        if k and k in idx:
            return idx[k]
    return None


# ---------------------------------------------------------------- headcount
def bands(rules):
    """rules.headcount_bands -> [(lo, hi or None, label)]"""
    out = []
    for label in rules["headcount_bands"]:
        n = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", label)]
        if n:
            out.append((n[0], n[1] if len(n) > 1 else None, label))
    return out


def band_for(n, rules):
    for lo, hi, label in bands(rules):
        if n >= lo and (hi is None or n <= hi):
            return label
    return None


def fmt_range(lo, hi):
    return f"{lo:,}-{hi:,}" if hi is not None else f"{lo:,}+"


def band_for_range(lo, hi, rules):
    """Band for a size bucket from another site. A closed bucket that sits inside one rules band takes that band ('1k-5k' -> '1,001-5,000');
    one that spans two bands is reported as it is.
    An open bucket ('5000+') maps to the top band only when it starts there; otherwise it is reported as it is ('5,001+'), not squeezed into a band."""
    bs = bands(rules)
    if hi is not None:
        for blo, bhi, label in bs:
            if hi >= blo and (bhi is None or hi <= bhi):
                return label if lo >= blo - 1 else fmt_range(lo, hi)       # '1k-5k' is the 1,001-5,000 band; '20-100' spans two bands and stays '20-100'
        return fmt_range(lo, hi)
    top = bs[-1] if bs else None
    if top and top[1] is None and lo + 1 >= top[0]:
        return top[2]
    return fmt_range(lo + 1 if lo % 10 == 0 else lo, None)


def band_bounds(label):
    """'51-200' -> (51, 200); '10,001+' -> (10001, None); anything else -> (None, None)"""
    n = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", label or "")]
    if len(n) >= 2:
        return n[0], n[1]
    if len(n) == 1 and "+" in label:
        return n[0], None
    return None, None


def parse_size(value):
    """A board's size value -> ("n", 242) | ("range", lo, hi) | None.
    Reads 242, '242', 'SIZE_51_200', '51-200 employees', '10,001+ employees', '5000+', '1 employee', 'SIZE_10001_PLUS'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return ("n", int(value)) if value > 0 else None
    s = str(value).strip().lower().replace(",", "")
    m = re.match(r"(?:size_)?(\d+)\s*(?:_|-|–|to)\s*(\d+)", s)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return ("range", lo, hi) if hi >= lo else ("range", lo, None)
    m = re.match(r"(?:size_)?(\d+)\s*(?:\+|_plus)", s)
    if m:
        return ("range", int(m.group(1)), None)
    m = re.match(r"(\d+)(?:\s*(?:employees?|people|members))?$", s)
    if m and int(m.group(1)) > 0:
        return ("n", int(m.group(1)))
    return None


def _hc(size, source, rules):
    """-> {"headcount", "headcount_band", "headcount_source"} from a parsed size, or None."""
    if not size:
        return None
    if size[0] == "n":
        return {"headcount": size[1], "headcount_band": band_for(size[1], rules), "headcount_source": source}
    return {"headcount": None, "headcount_band": band_for_range(size[1], size[2], rules), "headcount_source": source}


def board_label(job, rules):
    return (rules.get("boards", {}).get(job.get("source") or "", {}) or {}).get("label") or (job.get("source") or "the job board")


# ---------------------------------------------------------------- funding stage
def map_stage(raw, rules):
    """A site's own stage / round name -> one of rules.funding_stages, or None when it does not say a stage we report.
    'Series E' and later, 'Pre-IPO' -> Late stage. 'Unfunded' / 'Bootstrapped' -> Bootstrapped. 'Pre-Series A' is still Seed.
    Angel, debt, grant, 'Funding Raised', 'Acquired', 'Private Equity' name no stage in the list: None, never a guess."""
    if not raw or not isinstance(raw, str):
        return None
    s = re.sub(r"[\s_]+", " ", raw).strip().lower()
    allowed = {x.lower(): x for x in rules["funding_stages"] if x.lower() != "not found"}
    pick = lambda label: allowed.get(label.lower())
    if s in allowed:
        return allowed[s]
    if re.search(r"\b(unfunded|bootstrap(ped)?|self[- ]funded)\b", s):
        return pick("Bootstrapped")
    if re.search(r"\bpre[- ]?ipo\b|\blate[- ]stage\b", s):
        return pick("Late stage")
    if re.search(r"\b(ipo|public|listed|post[- ]ipo)\b", s):
        return pick("Public")
    m = re.search(r"\bpre[- ]?series ([a-z])\b", s)
    if m:
        prev = {"a": "Seed", "b": "Series A", "c": "Series B", "d": "Series C"}.get(m.group(1))
        return pick(prev) if prev else pick("Late stage")
    m = re.search(r"\bseries ([a-z])", s)
    if m:
        return pick("Series " + m.group(1).upper()) or (pick("Late stage") if m.group(1) >= "e" else None)
    if re.search(r"\bpre[- ]?seed\b", s):
        return pick("Pre-seed")
    if re.search(r"\bseed\b", s):
        return pick("Seed")
    return None


def _usd(v):
    try:
        v = int(float(v))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _funding(job, hints, recs, ctx):
    """Merge every funding source. Order of trust for the stage: hand-checked file, Tracxn, Wellfound company page, the board's own field."""
    rules, cands = ctx.rules, []
    man = recs.get("manual")
    if man:
        note = (man.get("note") or "").split(",")[0]
        cands.append({"stage": map_stage(note, rules), "raised": _usd(man.get("raised_usd")), "source": man.get("source"), "url": man.get("url"),
                      "round": note if map_stage(note, rules) else None})
    tx = recs.get("tx")
    if tx:
        cands.append({"stage": map_stage(tx.get("stage"), rules) or map_stage(tx.get("latest_round"), rules), "raised": _usd(tx.get("raised_usd")),
                      "source": "Tracxn", "url": tx.get("url"), "round": tx.get("latest_round"), "date": tx.get("latest_date"), "investors": tx.get("investors")})
    wf = recs.get("wf")
    if wf:
        last = next((r for r in wf.get("rounds") or [] if map_stage(r.get("type"), rules)), None)
        cands.append({"stage": map_stage(last["type"], rules) if last else None, "raised": _usd(wf.get("raised_usd")), "source": "Wellfound", "url": wf.get("url"),
                      "round": last["type"] if last else None, "date": last.get("date") if last else None})
    if hints.get("funding_stage") or hints.get("raised_usd"):
        cands.append({"stage": map_stage(hints.get("funding_stage"), rules), "raised": _usd(hints.get("raised_usd")), "source": board_label(job, rules),
                      "url": job.get("company_url") or job.get("url"), "round": hints.get("funding_stage") if isinstance(hints.get("funding_stage"), str) else None})
    for which in ("wff", "twf"):
        r = recs.get(which)
        if r and _usd(r.get("raised")):
            slug = r.get("slug") or wf_slug((recs.get("uni") or {}).get("wf_url"))
            cands.append({"stage": None, "raised": _usd(r.get("raised")), "source": "Wellfound", "url": f"https://wellfound.com/company/{slug}" if slug else None})
    boot = next((c for c in cands if c["stage"] and c["stage"].lower() == "bootstrapped"), None)
    real = next((c for c in cands if c["stage"] and c is not boot and c["stage"].lower() != "bootstrapped"), None)
    money = max((c for c in cands if c.get("raised")), key=lambda c: c["raised"], default=None)
    chosen = real or (None if money else boot)       # a page saying 'unfunded' loses to any source that shows money raised
    src = chosen or money
    return {"funding_stage": chosen["stage"] if chosen else None, "raised_usd": money["raised"] if money else None,
            "latest_round": (chosen or {}).get("round"), "latest_round_date": (chosen or {}).get("date"),
            "investors": next((c["investors"] for c in cands if c.get("investors")), None),
            "funding_source": src["source"] if src else None, "funding_url": src.get("url") if src else None}


# ---------------------------------------------------------------- profile
def _one_line(s, cap=240):
    """One line: a long description is cut at its first sentence, or at `cap` characters."""
    s = re.sub(r"\s+", " ", s or "").strip()
    if len(s) > 160 and cap <= 240:
        m = re.search(r"^(.{40,%d}?[.!?])(?=\s+[A-Z0-9])" % cap, s)
        if m:
            return m.group(1)
    return (s if len(s) <= cap else s[:cap - 1].rstrip() + "…") or None


def _records(job, ctx):
    """Every cache record that belongs to this company (name-guarded), by source."""
    name = job.get("company") or ""
    hints = job.get("company_hints") or {}
    ks = names.keys(name)
    recs = {}
    uni = _first(_load(ctx, "uni"), ks)
    if uni:
        recs["uni"] = uni
    mesa = mesa_entry(name, ctx)
    wf = _first(_load(ctx, "wf"), ks)
    known_slug = wf_slug(job.get("company_url")) or wf_slug((uni or {}).get("wf_url"))
    if wf and (names.same_company(name, wf.get("name")) or (known_slug and wf.get("slug") == known_slug)):
        recs["wf"] = wf
    # LinkedIn: only through a page address we were given (the job's, the board hint's, the universe's, the company's own Wellfound page)
    # or Mesa's name-verified lookup; never by guessing the address from the name
    li_idx = _li_index(ctx)
    for u in (job.get("company_url"), hints.get("linkedin_url"), (uni or {}).get("li_url"), (recs.get("wf") or {}).get("linkedin_url")):
        s = li_slug(u)
        if s and s in li_idx and _hit(li_idx[s][1]):
            recs["li"] = li_idx[s][1]; recs["li_url"] = li_idx[s][0]
            break
    if "li" not in recs and mesa:
        t = _load(ctx, "tli").get(mesa["key"])
        if _hit(t):
            recs["li"] = t; recs["li_url"] = t.get("url")
    tx = _first(_load(ctx, "tx"), ks)
    if tx and names.same_company(name, tx.get("name")):
        recs["tx"] = tx
    ab = _first(_load(ctx, "ab"), ks)
    if ab and names.same_company(name, ab.get("name")):
        recs["ab"] = ab
    wff = _first(_load(ctx, "wff"), ks)
    if wff and names.same_company(name, wff.get("name")):
        recs["wff"] = wff
    if mesa:
        twf = _load(ctx, "twf").get(mesa["key"])
        if _hit(twf) and names.same_company(name, twf.get("name")):
            recs["twf"] = twf
    man = _first({k: v for k, v in _load(ctx, "manual").items() if isinstance(v, dict)}, ks)
    if man:
        recs["manual"] = man
    recs["mesa"] = mesa
    return recs


def cached(job, ctx):
    """Which caches hold something for this job's company (for the run statistics)."""
    return sorted(k for k, v in _records(job, ctx).items() if v and k in ("li", "tx", "ab", "wf", "wff", "twf", "manual", "uni"))


def _headcount(job, hints, recs, rules):
    """Preference when sources disagree: LinkedIn, Tracxn, AmbitionBox, Wellfound, then whatever the board itself said."""
    board = board_label(job, rules)
    hint = _hc(parse_size(hints.get("headcount")), board, rules) or _hc(parse_size(hints.get("size_band")), board, rules)
    cands = []
    li = recs.get("li")
    if li:
        cands.append(_hc(parse_size(li.get("headcount")), "LinkedIn", rules) or _hc(parse_size(li.get("size")), "LinkedIn", rules))
    if job.get("source") == "linkedin":
        cands.append(hint)
    tx = recs.get("tx")
    if tx:
        cands.append(_hc(parse_size(tx.get("employees")), "Tracxn", rules))
    ab = recs.get("ab")
    if ab and ab.get("hc_lo") is not None:
        lo, hi = ab["hc_lo"], ab.get("hc_hi")
        if hi is not None and hi < lo:
            hi = None                                   # v1 read '50k-1 Lakh' as (50000, 1): keep the floor only
        if not (hi is None and lo < 1000):              # v1 read '1 Lakh+' as (1, None): unusable, skip it
            cands.append(_hc(("range", lo, hi), "AmbitionBox", rules))
    for which in ("wf", "wff", "twf"):
        r = recs.get(which)
        if r:
            cands.append(_hc(parse_size(r.get("size")), "Wellfound", rules))
    if job.get("source") == "wellfound":
        cands.append(hint)
    uni = recs.get("uni")
    if uni and uni.get("size"):
        cands.append(_hc(parse_size(uni["size"]), "Y Combinator" if uni.get("source") == "yc" else "Wellfound", rules))
    cands.append(hint)
    return next((c for c in cands if c), {"headcount": None, "headcount_band": None, "headcount_source": None})


def _year(v):
    try:
        y = int(str(v)[:4])
        return y if 1700 <= y <= 2100 else None
    except (TypeError, ValueError):
        return None


def profile(job, ctx):
    """Merge job['company_hints'] with every cache into the company_profile dict. Never guesses: unknown stays None."""
    rules = ctx.rules
    name = (job.get("company") or "").strip()
    hints = job.get("company_hints") or {}
    recs = _records(job, ctx)
    li, tx, ab, wf, uni = (recs.get(k) or {} for k in ("li", "tx", "ab", "wf", "uni"))
    p = dict.fromkeys(PROFILE_KEYS)
    p["name"] = name
    p.update(_headcount(job, hints, recs, rules))
    p["founded"] = next((y for y in map(_year, (li.get("founded"), tx.get("founded"), ab.get("founded"), hints.get("founded"), uni.get("founded"))) if y), None)
    p["company_type"] = (li.get("type") or hints.get("company_type") or None)
    p["industry"] = (li.get("industry") or hints.get("industry") or uni.get("industry") or None)
    p.update(_funding(job, hints, recs, ctx))
    p["about"] = _one_line(wf.get("pitch") or tx.get("about") or hints.get("about") or hints.get("tagline") or li.get("about"))
    long_hint = hints.get("about") if isinstance(hints.get("about"), str) and len(hints["about"]) > 160 else None
    p["about_long"] = _one_line(wf.get("product") or hints.get("about_long") or long_hint, 600)
    p["website"] = hints.get("website") or wf.get("website") or uni.get("website") or li.get("website") or None
    p["on_mesa_list"] = bool(recs.get("mesa"))
    co = rules["company"]
    p["scaled_startup"] = names.on_list(name, co["scaled_startups"], rules) is not None
    p["legacy_or_mnc"] = names.on_list(name, co["legacy_or_mnc"], rules) is not None
    return p


# ---------------------------------------------------------------- assess
def _size_text(p):
    """'4,200 employees per LinkedIn' / '51-200 employees per AmbitionBox' and the (lo, hi) the cap is tested against."""
    src = p.get("headcount_source") or "an unnamed source"
    if p.get("headcount") is not None:
        n = int(p["headcount"])
        return f"{n:,} employee{'' if n == 1 else 's'} per {src}", n, n
    lo, hi = band_bounds(p.get("headcount_band"))
    if lo is None:
        return None, None, None
    return f"{p['headcount_band']} employees per {src}", lo, hi


def _in(value, options):
    v = (value or "").strip().lower()
    return next((o for o in options if o.lower() == v), None) if v else None


_in_industry = names.in_list


def assess(profile, rules):
    """-> (status, detail, notes). fail: on the MNC / legacy list, a dropped company type, a legacy industry, over the headcount cap or founded
    before the cut-off (the last two unless it is a listed scaled startup). pass: a listed scaled startup, or a verified headcount within the cap
    with nothing against it. Otherwise unknown. Mesa's own list adds a note; it never proves size and never overrides the MNC list."""
    co = rules["company"]
    cap, min_year = co["max_headcount"], co["min_founded_year"]
    name = profile.get("name") or "The company"
    notes = ["On Mesa list"] if profile.get("on_mesa_list") else []
    size, lo, hi = _size_text(profile)
    if profile.get("legacy_or_mnc"):
        entry = names.on_list(name, co["legacy_or_mnc"], rules)
        extra = " (Mesa's own list does not override this)" if profile.get("on_mesa_list") else ""
        return "fail", f"{name} is on the MNC / legacy corporate list{f' as {entry}' if entry and entry.lower() != name.lower() else ''}{extra}.", notes
    if profile.get("scaled_startup"):
        return "pass", f"{name} is on the scaled-startup list, which is kept at any size{f' ({size})' if size else ''}.", notes
    t = _in(profile.get("company_type"), co["drop_company_types"])
    if t:
        return "fail", f"Company type is {t}, which is not a startup.", notes
    ind = _in_industry(profile.get("industry"), co["legacy_industries"])
    if ind:
        return "fail", f"Industry is {ind}, a legacy sector that is dropped.", notes
    if lo is not None and lo > cap:
        return "fail", f"{size} (cap is {cap:,}).", notes
    founded = profile.get("founded")
    if founded and founded < min_year:
        return "fail", f"Founded in {founded}, before {min_year}: a legacy company, not a startup.", notes
    if lo is not None and hi is not None and hi <= cap:
        extra = f"; founded {founded}" if founded else ""
        stage = f"; {profile['funding_stage']}" if profile.get("funding_stage") else ""
        return "pass", f"{size} (cap is {cap:,}){extra}{stage}.", notes
    notes = ["Headcount not verified"] + notes
    if lo is not None:
        return "unknown", f"Headcount not verified: {size}, which does not settle the cap of {cap:,}.", notes
    known = [x for x in (f"founded {founded}" if founded else "", profile.get("funding_stage") or "", "on Mesa's company list" if profile.get("on_mesa_list") else "") if x]
    return "unknown", "Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound" + (f" ({', '.join(known)})." if known else "."), notes


# ---------------------------------------------------------------- live lookups
def _needs(p):
    return {"headcount": p.get("headcount") is None and not p.get("headcount_band"), "funding": not p.get("funding_stage"), "about": not p.get("about")}


class _Site:
    """One site's budget and stop switch for this run."""
    def __init__(self, ctx, site, kind, cap=None):
        self.ctx, self.site, self.kind, self.cap = ctx, site, kind, cap
        self.pages = self.found = self.missed = self.errors = 0
        self.stopped = None

    def fetch(self, url):
        """-> (status, final_url, body) or None when this site is finished for the run (budget spent or blocked)."""
        if self.stopped:
            return None
        if self.cap is not None and self.pages >= self.cap:
            self.stopped = f"stopped at the {self.cap}-page limit for this call"
            return None
        if not self.ctx.spend(self.site, self.kind):
            self.stopped = "pacing budget in rules.json is used up"
            return None
        self.ctx.pace(self.site)
        self.pages += 1
        status, final, body = pages.http_get(url)
        if status in pages.BLOCK_CODES:
            self.stopped = f"blocked (HTTP {status})"
        elif status is None or status >= 500:
            self.errors += 1
            if self.errors >= 3:
                self.stopped = f"three network errors in a row ({body[:60] if status is None else status})"
        else:
            self.errors = 0
        return status, final, body

    def stats(self):
        return {"pages": self.pages, "found": self.found, "not_found": self.missed, "stopped": self.stopped}


def _companies(jobs, ctx):
    """One entry per company: (cache key, representative job)."""
    seen, out = set(), []
    for j in jobs:
        k = names.key(j.get("company") or "")
        if k and k not in seen:
            seen.add(k); out.append((k, j))
    return out


def _wellfound(todo, ctx, site):
    cache = dict(_load(ctx, "wf")); uni = _load(ctx, "uni"); twf = _load(ctx, "twf")
    added = {}
    for k, job in todo:
        if k in cache or site.stopped:
            continue
        name = job.get("company") or ""
        mesa = mesa_entry(name, ctx)
        known = [s for s in (wf_slug(job.get("company_url")), wf_slug((uni.get(k) or {}).get("wf_url")), ((twf.get(mesa["key"]) or {}).get("slug") if mesa else None)) if s]
        rec, clean = None, True
        for sl in list(dict.fromkeys(known + names.slugs(name)))[:3]:
            got = site.fetch(f"https://wellfound.com/company/{sl}")
            if got is None or got[0] != 200:
                if got is None or got[0] != 404:
                    clean = False                      # blocked / network error: not an answer
                if site.stopped:
                    break
                continue
            r = pages.parse_wellfound(got[2], sl)
            if r and (sl in known or names.same_company(name, r.get("name"))):
                rec = r
                break
        if rec:
            cache[k] = added[k] = rec; site.found += 1
        elif clean:
            cache[k] = added[k] = {"miss": True, "checked": ctx.today.isoformat()}; site.missed += 1
    _save_added(ctx, "wf", added)


def _ambitionbox(todo, ctx, site):
    cache = dict(_load(ctx, "ab"))
    added = {}
    strip = lambda n: re.sub(r"[^a-z0-9]+", "-", names._GUARD_STRIP.sub(" ", names.primary(n).lower())).strip("-")
    for k, job in todo:
        if k in cache or site.stopped:
            continue
        name = job.get("company") or ""
        rec, clean = None, True
        for sl in list(dict.fromkeys([names.slugs(name)[0] if names.slugs(name) else "", strip(name)]))[:2]:
            if not sl:
                continue
            got = site.fetch(f"https://www.ambitionbox.com/overview/{sl}-overview")
            if got is None or got[0] != 200:
                if got is None or got[0] != 404:
                    clean = False
                if site.stopped:
                    break
                continue
            r = pages.parse_ambitionbox(got[2])
            if r and names.same_company(name, r.get("name")):
                rec = dict(r, slug=sl)
                break
        if rec:
            cache[k] = added[k] = rec; site.found += 1
        elif clean:
            cache[k] = added[k] = {"miss": True, "checked": ctx.today.isoformat()}; site.missed += 1
    _save_added(ctx, "ab", added)


def _linkedin(todo, ctx, site):
    cache = dict(_load(ctx, "li")); uni = _load(ctx, "uni"); wfc = _load(ctx, "wf")
    idx = _li_index(ctx)
    added = {}
    # companies with no headcount at all come first; then those whose only figure is a self-declared Wellfound / AmbitionBox / board bucket
    todo = sorted(todo, key=lambda kj: 0 if _needs(profile(kj[1], ctx))["headcount"] else 1)
    for k, job in todo:
        if site.stopped:
            break
        hints = job.get("company_hints") or {}
        url = next((u for u in (job.get("company_url"), hints.get("linkedin_url"), (uni.get(k) or {}).get("li_url"), (wfc.get(k) or {}).get("linkedin_url")) if li_slug(u)), None)
        if not url or li_slug(url) in idx:
            continue
        url = url.split("?")[0]
        got = site.fetch(url)
        if got is None:
            break
        wall = pages.linkedin_wall(*got)
        if wall:
            site.stopped = f"LinkedIn wall: {wall}"            # stop at the first wall; nothing is recorded for this company
            break
        if got[0] == 404:
            cache[url] = added[url] = {"miss": True, "checked": ctx.today.isoformat()}; site.missed += 1
            continue
        r = pages.parse_linkedin(got[2]) if got[0] == 200 else None
        if r and (li_slug(job.get("company_url")) == li_slug(url) or names.same_company(job.get("company") or "", r.get("name"))):
            cache[url] = added[url] = r; site.found += 1
    _save_added(ctx, "li", added)


def _tracxn(todo, ctx, site, search):
    cache = dict(_load(ctx, "tx")); urls = dict(_load(ctx, "txu"))
    by_key = {}
    for org, us in urls.items():
        by_key.setdefault(names.key(org), us)
    added, new_urls = {}, {}
    searched = search_failed = 0
    order = sorted(todo, key=lambda kj: 0 if by_key.get(kj[0]) else 1)        # addresses we already hold come first
    for k, job in order:
        if site.stopped:
            break
        if k in cache:
            continue
        name = job.get("company") or ""
        us = by_key.get(k)
        if us is None:
            if not search or search_failed >= 2:
                continue
            ctx.pace("tracxn")
            found, ok = pages.tracxn_search(names.primary(name))
            searched += 1
            if not ok:
                search_failed += 1                      # could not search: leave the company for another run, record nothing
                continue
            search_failed = 0
            urls[name] = new_urls[name] = found; by_key[k] = us = found
        best, clean = None, True
        for u in us[:3]:
            got = site.fetch(u)
            if got is None or got[0] != 200:
                if got is None or got[0] != 404:
                    clean = False
                if site.stopped:
                    break
                continue
            r = pages.parse_tracxn(got[2], u)
            if r and names.same_company(name, r.get("name")):
                if best is None or ("India" in (r.get("hq") or "") and "India" not in (best.get("hq") or "")):
                    best = r
                if "India" in (r.get("hq") or ""):
                    break
        if best:
            cache[k] = added[k] = best; site.found += 1
        elif clean and not site.stopped:
            cache[k] = added[k] = {"miss": True, "checked": ctx.today.isoformat()}; site.missed += 1
    _save_added(ctx, "tx", added)
    _save_added(ctx, "txu", new_urls)
    return {"searches": searched, "searches_failed": search_failed}


def lookup(jobs, ctx, max_pages=None, search=True):
    """Live lookups for companies still missing headcount / funding stage / one-line description. Order: Wellfound company page, AmbitionBox,
    LinkedIn company page (stops at the first wall), Tracxn (addresses already in cache/tracxn_urls.json first). Every page is paced with
    ctx.pace and counted with ctx.spend; results are written to cache/ after each site, so a second run resumes where this one stopped.
    A blocked or failed request records nothing: only a clean 'page does not exist' is remembered as not found.
    max_pages: optional {site: n} to bound one call further (used while developing)."""
    stats = {"live": bool(ctx.live), "companies": 0, "needing_lookup": 0, "wellfound": None, "ambitionbox": None, "linkedin": None, "tracxn": None}
    comps = _companies(jobs, ctx)
    stats["companies"] = len(comps)
    if not ctx.live:
        return stats
    mp = max_pages or {}
    def need(what):
        out = []
        for k, j in comps:
            p = profile(j, ctx)
            n = _needs(p)
            # the spec names the LinkedIn company page as the place to read size, and Wellfound buckets are known to understate large
            # companies, so a figure from a weaker source is confirmed on LinkedIn when the page address is known
            n["confirm"] = not n["headcount"] and p.get("headcount_source") not in ("LinkedIn", "Tracxn") and not p.get("legacy_or_mnc") and not p.get("scaled_startup")
            if any(n[w] for w in what):
                out.append((k, j))
        return out

    stats["needing_lookup"] = len(need(("headcount", "funding", "about")))
    steps = [("wellfound", "pages", ("headcount", "funding", "about"), _wellfound), ("ambitionbox", "pages", ("headcount",), _ambitionbox),
             ("linkedin", "company_views", ("headcount", "confirm"), _linkedin), ("tracxn", "pages", ("funding", "headcount", "about"), _tracxn)]
    for site_key, kind, what, fn in steps:
        site = _Site(ctx, site_key, kind, mp.get(site_key))
        todo = need(what)
        try:
            extra = fn(todo, ctx, site, search) if site_key == "tracxn" else fn(todo, ctx, site)
        except Exception as e:                               # one site failing must not stop the others
            site.stopped = f"error: {type(e).__name__}: {e}"[:160]
            extra = None
        stats[site_key] = dict(site.stats(), **(extra or {}))
        if site.stopped:
            ctx.log(f"enrich lookup: {site_key} stopped: {site.stopped}")
    stats["lookups_made"] = sum((stats[s] or {}).get("pages", 0) for s in ("wellfound", "ambitionbox", "linkedin", "tracxn"))
    return stats
