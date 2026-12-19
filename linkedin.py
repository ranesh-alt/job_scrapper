"""LinkedIn public (logged-out) job scraper via headless Microsoft Edge (Playwright). No login, no account, no API.

Why a real browser: plain HTTP to linkedin.com is walled (429 / 404 page), but the public /jobs/search page renders
normally in a browser and lists title, company, company URL, location and the posted date. Job detail pages add the
description, seniority and applicant count; public company pages add the employee count.
Everything is cached on disk so each run only touches new jobs/companies. Pacing is deliberately slow.
"""
import json, random, re, time
from pathlib import Path
from urllib.parse import quote

CACHE = Path(__file__).parent / "cache"
DAYS = 10
FAMILY_QUERIES = {
    "Generalist": '"chief of staff" OR "founders office" OR "founder\'s office" OR "business operations" OR "program manager" OR strategy',
    "Product": '"product manager" OR "product lead" OR "technical program manager"',
    "Growth & Marketing": 'growth OR "performance marketing" OR "brand manager" OR gtm OR "go-to-market"',
    "Commercial": 'partnerships OR "key account" OR "enterprise sales" OR "business development"',
}
CITIES = ["Bengaluru", "Mumbai", "Delhi", "Gurugram", "Noida", "Hyderabad", "Pune"]   # the 8 Tier-1 cities (Delhi-NCR = Delhi/Gurugram/Noida)
EXTRACT_CARDS = """() => Array.from(document.querySelectorAll('.base-card')).map(c => {
  const a = c.querySelector('a.base-card__full-link'), t = c.querySelector('time'), im = c.querySelector('img');
  const co = c.querySelector('.base-search-card__subtitle a');
  return {title: (c.querySelector('.base-search-card__title')||{}).innerText, company: (c.querySelector('.base-search-card__subtitle')||{}).innerText,
          company_url: co ? co.href : null, loc: (c.querySelector('.job-search-card__location')||{}).innerText,
          date: t ? t.getAttribute('datetime') : null, href: a ? a.href : null,
          logo: im ? (im.getAttribute('data-delayed-url') || im.src) : null};
})"""
EXTRACT_DETAIL = """() => ({
  desc: (document.querySelector('.show-more-less-html__markup')||{}).innerText || '',
  crit: Array.from(document.querySelectorAll('.description__job-criteria-item')).map(e => e.innerText.trim()),
  sal: (document.querySelector('.compensation__salary, .salary')||{}).innerText || '',
  apps: (document.querySelector('.num-applicants__caption, .num-applicants')||{}).innerText || '',
  closed: document.body.innerText.includes('No longer accepting applications')
})"""


import collector


def _load(name):
    f = CACHE / name
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def _save(name, d):
    CACHE.mkdir(exist_ok=True)
    (CACHE / name).write_text(json.dumps(d), encoding="utf-8")


class Wall(Exception):
    """LinkedIn is serving a login/sign-up wall (rate limit): stop this stage instead of hammering it."""


def _walled(pg):
    """True when LinkedIn is serving a login / sign-up / home redirect instead of the page we asked for (rate-limit wall)."""
    u, t = pg.url, (pg.title() or "")
    if any(x in u for x in ("authwall", "/login", "/checkpoint", "/signup")):
        return True
    if u.rstrip("/") in ("https://www.linkedin.com", "http://www.linkedin.com"):
        return True
    return bool(re.search(r"^(sign up|log in)|log in or sign up|^loading https", t, re.I))


def _launch(p):
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(locale="en-US", viewport={"width": 1366, "height": 900})
    return b, ctx.new_page()


def _job_id(href):
    m = re.search(r"-(\d{6,})\?|/view/(\d{6,})", href or "")
    return (m.group(1) or m.group(2)) if m else None


PROFILE_QUERIES = {  # one narrow query per target profile, so a busy generic term can't crowd the others out of LinkedIn's 60-card cap
    "Chief of Staff": '"chief of staff"',
    "Founder's Office": '"founders office" OR "founder\'s office" OR "founders associate"',
    "Strategy": '"strategy manager" OR "strategy lead" OR "strategy and operations"',
    "Program / Ops": '"program manager" OR "operations manager" OR "business operations"',
    "Product Manager": '"product manager" OR "product lead"',
    "TPM": '"technical program manager"',
    "Growth": '"growth manager" OR "growth lead" OR "growth marketing"',
    "Performance Marketing": '"performance marketing"',
    "Brand": '"brand manager" OR "brand marketing"',
    "GTM": 'gtm OR "go-to-market"',
    "Partnerships": '"partnerships manager" OR "partnerships lead" OR alliances',
    "Key Account": '"key account manager" OR "key accounts"',
    "Enterprise Sales": '"enterprise sales"',
    "Business Development": '"business development manager" OR "business development lead"',
}


def search_profiles(log=print, per_run=2):
    """Profile-specific deep queries; a cursor rotates through the 14 profiles (3 per run x 10 cities)."""
    names = list(PROFILE_QUERIES)
    cur = _load("profile_cursor.json").get("i", 0) % len(names)
    pick = [names[(cur + k) % len(names)] for k in range(per_run)]
    log(f"LinkedIn profile queries: {', '.join(pick)}")
    jobs, errors = search(log, 120, {n: PROFILE_QUERIES[n] for n in pick})
    _save("profile_cursor.json", {"i": cur + per_run})
    return jobs, errors


def search(log=print, max_cards=120, families=None, cities=None, extra="", mode=None):
    from playwright.sync_api import sync_playwright
    jobs, errors = {}, {}
    with sync_playwright() as p:
        b, pg = _launch(p)
        try:
            for fam, q in (families or FAMILY_QUERIES).items():
                for city in (cities or CITIES):
                    url = (f"https://www.linkedin.com/jobs/search/?keywords={quote(q)}&location={quote('India' if city == 'India' else city + ', India')}"
                           f"&f_TPR=r{DAYS * 86400}&f_JT=F&f_E=2%2C3%2C4&sortBy=DD{extra}")
                    try:
                        pg.goto(url, wait_until="domcontentloaded", timeout=45000); time.sleep(3)
                        if _walled(pg):
                            time.sleep(90)    # cool down once, then retry; still walled -> stop the whole search rather than hammer LinkedIn
                            pg.goto(url, wait_until="domcontentloaded", timeout=45000); time.sleep(3)
                            if _walled(pg):
                                errors[f"{fam}/{city}"] = "wall (rate limit): search stopped"; log("  LinkedIn wall: stopping this search stage"); raise Wall()
                        stall = 0
                        for _ in range(10):
                            n = pg.locator(".base-card").count()
                            if n >= max_cards:
                                break
                            pg.mouse.wheel(0, 7000); time.sleep(1.3)
                            btn = pg.locator("button.infinite-scroller__show-more-button:visible")
                            if btn.count():
                                btn.first.click(); time.sleep(1.6)
                            if pg.locator(".base-card").count() == n:
                                stall += 1
                                if stall >= 2:
                                    break
                        cards = pg.evaluate(EXTRACT_CARDS)
                        for c in cards:
                            jid = _job_id(c["href"])
                            if not jid or not c["title"]:
                                continue
                            jobs[jid] = {
                                "source": "linkedin", "id": f"li-{jid}", "_jid": jid, "title": c["title"].strip(),
                                "organization": (c["company"] or "").strip(), "organization_url": (c["company_url"] or "").split("?")[0],
                                "organization_logo": c["logo"], "url": f"https://www.linkedin.com/jobs/view/{jid}",
                                "date_posted": (c["date"] + "T00:00:00") if c["date"] else None,
                                "locations_normalized": [(c["loc"] or "").strip()], "ai_work_arrangement": None,
                                "job_type": "full-time", "ctc": "", "experience": "", "headcount": "", "headcount_n": None,
                                "search_family": fam,
                            }
                            if mode: jobs[jid]["work_mode_src"] = mode
                        log(f"linkedin {fam} / {city}: {len(cards)} cards (total unique {len(jobs)})")
                    except Exception as e:
                        errors[f"{fam}/{city}"] = str(e)[:120]
                    time.sleep(random.uniform(3, 6))
        except Wall:
            pass
        finally:
            b.close()
    return list(jobs.values()), errors


PAY_RANGE_LPA = re.compile(r"\b\d{1,3}(?:\.\d+)?\s?(?:L|LPA|lakhs?|lacs?)?\s?(?:-|–|to)\s?\d{1,3}(?:\.\d+)?\s?(?:LPA|lakhs?|lacs?|L\b)(?:\s?(?:per annum|p\.a\.|CTC))?", re.I)


def find_pay(text):
    """Pay text from a job description: '₹18L - ₹30L', 'Compensation: 25-40 LPA + equity', 'CTC 20-28 lakhs'. Skips funding/revenue sentences."""
    for rx in (PAY_RANGE, PAY_RANGE_LPA):
        for m in rx.finditer(text or ""):
            if not NOT_PAY_CONTEXT.search(text[max(0, m.start() - 70):m.start()] + m.group(0)):
                return m.group(0)
    return ""


PAY_RANGE = re.compile(r"(?:₹|INR|Rs\.?)\s?[\d,.]+\s?(?:L|LPA|lakhs?|lacs?|k|cr)?\s?(?:-|–|to)\s?(?:₹|INR|Rs\.?)?\s?[\d,.]+\s?(?:L|LPA|lakhs?|lacs?|k|cr)?(?:\s?(?:LPA|per annum|p\.a\.|per month|/month))?", re.I)
NOT_PAY_CONTEXT = re.compile(r"funding|raised|backed|valuation|series [a-e]|revenue|turnover|investment|grant", re.I)


def clean_pay(t):
    """A pay string must look like a pay range, be short, and not be a sentence about funding/revenue."""
    t = (t or "").strip()
    if not t or len(t) > 70 or NOT_PAY_CONTEXT.search(t):
        return ""
    return t if (re.search(r"\d", t) and re.search(r"₹|\$|usd|inr|rs\.?|lpa|lakh|ctc", t, re.I)) else ""


def search_targets(names, log=print, batch=100):
    """Rotating sweep over the Mesa target-company list: LinkedIn keyword search per company (India, last 10 days),
    keeping only cards whose employer matches the company. A cursor in cache/target_cursor.json moves the window each run."""
    from playwright.sync_api import sync_playwright
    import funding
    cur = _load("target_cursor.json").get("i", 0) % max(1, len(names))
    todo = [names[(cur + k) % len(names)] for k in range(min(batch, len(names)))]
    jobs, errors = {}, {}
    log(f"LinkedIn target sweep: companies {cur + 1}-{cur + len(todo)} of {len(names)}")
    with sync_playwright() as p:
        b, pg = _launch(p)
        try:
            for i, name in enumerate(todo):
                url = (f"https://www.linkedin.com/jobs/search/?keywords={quote(name)}&location={quote('India')}"
                       f"&f_TPR=r{DAYS * 86400}&f_JT=F&sortBy=DD")
                try:
                    pg.goto(url, wait_until="domcontentloaded", timeout=45000); time.sleep(2.5)
                    if _walled(pg):
                        errors[name] = "login wall"; log("  target sweep: login wall, stopping"); break
                    want = funding.norm(name)
                    for c in pg.evaluate(EXTRACT_CARDS):
                        have = funding.norm(c["company"] or "")
                        if not have or not (have == want or (len(want) >= 6 and (have.startswith(want) or want.startswith(have)))):
                            continue
                        jid = _job_id(c["href"])
                        if not jid or not c["title"]:
                            continue
                        jobs[jid] = {"source": "linkedin", "id": f"li-{jid}", "_jid": jid, "title": c["title"].strip(), "organization": (c["company"] or "").strip(),
                                     "organization_url": (c["company_url"] or "").split("?")[0], "organization_logo": c["logo"], "url": f"https://www.linkedin.com/jobs/view/{jid}",
                                     "date_posted": (c["date"] + "T00:00:00") if c["date"] else None, "locations_normalized": [(c["loc"] or "").strip()],
                                     "ai_work_arrangement": None, "job_type": "full-time", "ctc": "", "experience": "", "headcount": "", "headcount_n": None,
                                     "search_family": "target list"}
                except Exception as e:
                    errors[name] = str(e)[:100]
                if i % 25 == 24:
                    log(f"  target sweep {i + 1}/{len(todo)}: {len(jobs)} jobs at target companies so far")
                time.sleep(random.uniform(2.5, 4.5))
        finally:
            b.close()
    _save("target_cursor.json", {"i": cur + len(todo)})
    log(f"LinkedIn target sweep done: {len(jobs)} jobs at target companies")
    return list(jobs.values()), errors


def _apply_cache(cands):
    det, comp = _load("li_detail.json"), _load("li_company.json")
    for j in cands:
        j.pop("work_mode_src", None)
        d = det.get(j.get("_jid")) or {}
        if d.get("wm"): j["work_mode_src"] = d["wm"]   # read from the full job description
        if d.get("snippet"): j["snippet"] = d["snippet"]
        if d:
            j["exp_min"] = d.get("exp_min"); j["seniority"] = d.get("seniority"); j["applicants"] = d.get("apps"); j["closed"] = d.get("closed")
            pay = clean_pay(d.get("sal")) or clean_pay(find_pay(d.get("snippet") or ""))   # older cache rows: re-read the saved description start
            if pay:
                j["ctc"] = pay
        c = comp.get(j["organization_url"]) or {}
        if c.get("headcount"):
            j["headcount_n"] = c["headcount"]; j["headcount"] = f"{c['headcount']:,}"
        if c.get("v") == 3:
            j["org_type"], j["org_founded"], j["org_industry"] = c.get("type"), c.get("founded"), c.get("industry")


def enrich_companies(cands, log=print, max_companies=150):
    """Public company page -> employee count. Cached forever per company URL (None = looked up, not shown)."""
    from playwright.sync_api import sync_playwright
    comp = _load("li_company.json")
    todo = []
    for j in cands:  # candidates arrive newest first
        u = j["organization_url"]
        if u and (u not in comp or comp[u].get("v") != 3) and u not in todo:  # redo lookups done with the old regex
            todo.append(u)
    todo = todo[:max_companies]
    log(f"LinkedIn company pages to look up: {len(todo)} (cached: {len(comp)})")
    if todo:
        with sync_playwright() as p:
            b, pg = _launch(p)
            try:
                for i, u in enumerate(todo):
                    try:
                        pg.goto(u, wait_until="domcontentloaded", timeout=45000); time.sleep(2.2)
                        if _walled(pg):
                            log("linkedin company: login wall, stopping"); break
                        pg.wait_for_load_state("load", timeout=15000)
                        t = pg.evaluate("document.body.innerText")
                        f = pg.evaluate("""() => { const o = {}; document.querySelectorAll('dt').forEach(e => { o[e.innerText.trim()] = e.nextElementSibling ? e.nextElementSibling.innerText.trim() : ''; }); return o; }""")
                        m = re.search(r"(\d[\d,]*)\+?(?:\s*[-–]\s*[\d,]+)?\s+employees", t)  # "988 employees", "10,001+ employees"
                        sz = re.search(r"(\d[\d,]*)", f.get("Company size", ""))
                        n = int(m.group(1).replace(",", "")) if m else (int(sz.group(1).replace(",", "")) if sz else None)
                        fy = re.search(r"(19|20)\d\d", f.get("Founded", ""))
                        comp[u] = {"headcount": n, "industry": f.get("Industry", ""), "type": f.get("Type", ""),
                                   "founded": int(fy.group()) if fy else None, "size": f.get("Company size", ""), "v": 3}
                    except Exception as e:
                        log(f"company {u[-30:]}: {str(e)[:60]}")
                    if i % 20 == 19:
                        _save("li_company.json", comp); log(f"  companies {i + 1}/{len(todo)}")
                    time.sleep(random.uniform(2.0, 3.5))
            finally:
                b.close()
        _save("li_company.json", comp)
    _apply_cache(cands)
    return sum(1 for j in cands if j.get("headcount_n"))


def enrich_details(cands, log=print, max_details=100):
    """Job page -> experience asked, seniority, applicants, pay text."""
    from playwright.sync_api import sync_playwright
    det = _load("li_detail.json")
    todo = [j for j in cands if "wm" not in (det.get(j["_jid"]) or {})][:max_details]   # also re-reads pages saved before work mode was captured
    log(f"LinkedIn job pages to read: {len(todo)} (cached: {len(det)})")
    if todo:
        with sync_playwright() as p:
            b, pg = _launch(p)
            try:
                for i, j in enumerate(todo):
                    try:
                        pg.goto(j["url"], wait_until="domcontentloaded", timeout=45000); time.sleep(2.2)
                        if _walled(pg):
                            log("linkedin detail: login wall, stopping"); break
                        pg.wait_for_load_state("load", timeout=15000)
                        d = pg.evaluate(EXTRACT_DETAIL)
                        text = d["desc"]
                        yrs = []
                        for m in re.finditer(r"(\d{1,2})\s*(?:\+|–|-|to)?\s*(?:\d{1,2})?\s*\+?\s*(?:years|yrs|year)", text, re.I):
                            if "experience" in text[max(0, m.start() - 70):m.end() + 70].lower():
                                yrs.append(int(m.group(1)))
                        sen = next((c.split("\n")[-1] for c in d["crit"] if c.lower().startswith("seniority")), "")
                        sal = d["sal"] or find_pay(text)   # "₹18L - ₹30L" or "25-40 LPA"; never a funding sentence
                        det[j["_jid"]] = {"exp_min": min(yrs) if yrs else None, "seniority": sen, "sal": sal.strip()[:160], "pay_text": find_pay(text),
                                          "apps": d["apps"].strip(), "snippet": text[:300], "closed": bool(d.get("closed")),
                                          "wm": collector.work_mode_text(text) or ""}
                    except Exception as e:
                        log(f"detail {j['_jid']}: {str(e)[:60]}")
                    if i % 20 == 19:
                        _save("li_detail.json", det); log(f"  details {i + 1}/{len(todo)}")
                    time.sleep(random.uniform(2.0, 3.5))
            finally:
                b.close()
        _save("li_detail.json", det)
    _apply_cache(cands)
    return sum(1 for j in cands if j["_jid"] in det)
