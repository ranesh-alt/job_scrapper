"""Naukri via its normal search pages (headless Edge), with Naukri's salary-band filter.

Key fact: Naukri's salary filter also matches salaries the employer HID ("Not disclosed"). A job returned for the
25-50 / 50-75 / 75-100 lakh bands therefore pays in that range even when the card says "Not disclosed".
We record that as pay evidence: ctc = "₹25L+ (Naukri salary band, figure hidden)".
"""
import json, random, re, time
from datetime import datetime, timezone
from urllib.parse import quote

KEYWORDS = {
    "chief of staff": "chief-of-staff", "founders office": "founders-office", "product manager": "product-manager",
    "growth manager": "growth-manager", "performance marketing": "performance-marketing", "brand manager": "brand-manager",
    "business development manager": "business-development-manager", "partnerships manager": "partnerships-manager",
    "key account manager": "key-account-manager", "enterprise sales": "enterprise-sales", "strategy manager": "strategy-manager",
    "program manager": "program-manager", "business operations": "business-operations", "gtm": "gtm",
}
CITIES = {"bangalore": "Bengaluru", "mumbai": "Mumbai", "delhi-ncr": "Delhi NCR", "hyderabad": "Hyderabad",
          "pune": "Pune"}
HIGH = ["25to50", "50to75", "75to100"]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 Edg/124.0"


def _ago(label, created_ms):
    if created_ms:
        return datetime.fromtimestamp(created_ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return None


def fetch(log=print, max_pages=1, days=10):
    from playwright.sync_api import sync_playwright
    out, seen = [], set()
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_context(locale="en-US", viewport={"width": 1366, "height": 900}, user_agent=UA).new_page()
        box = []
        pg.on("response", lambda r: box.append(r) if "/jobapi/v3/search" in r.url else None)
        try:
            for kw, slug in KEYWORDS.items():
                for city in CITIES:
                    for page in range(1, max_pages + 1):
                        url = (f"https://www.naukri.com/{slug}-jobs-in-{city}" + (f"-{page}" if page > 1 else "")
                               + f"?k={quote(kw)}&l={city}&jobAge={days}&" + "&".join(f"ctcFilter={c}" for c in HIGH))
                        try:
                            with pg.expect_response(lambda r: "/jobapi/v3/search" in r.url and r.status == 200, timeout=30000) as info:
                                pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                            d = info.value.json()
                        except Exception as e:
                            log(f"  naukri {kw}/{city}: {str(e)[:60]}"); continue
                        jd = d.get("jobDetails") or []
                        for x in jd:
                            if x.get("jobId") in seen:
                                continue
                            seen.add(x.get("jobId"))
                            ph = {q.get("type"): q.get("label") for q in x.get("placeholders", [])}
                            sal = ph.get("salary") or ""
                            disclosed = bool(re.search(r"\d", sal))
                            ctc = (sal.replace(" PA", "").replace("Lacs", "L").replace("Lakhs", "L")) if disclosed else "₹25L+ (Naukri salary band, figure hidden)"
                            if disclosed and "₹" not in ctc:
                                ctc = "₹" + ctc.replace("-", "L - ₹") if re.match(r"^\d+(\.\d+)?-\d+(\.\d+)?\s*L$", ctc.strip()) else "₹" + ctc
                            locs = [l.strip() for l in re.split(r",|/", ph.get("location") or "") if l.strip()]
                            out.append({
                                "source": "naukri", "id": f"nk-{x.get('jobId')}", "title": (x.get("title") or "").strip(), "organization": (x.get("companyName") or "").strip(),
                                "organization_url": "", "organization_logo": x.get("logoPathV3") or x.get("logoPath"),
                                "url": "https://www.naukri.com" + x["jdURL"] if (x.get("jdURL") or "").startswith("/") else x.get("jdURL"),
                                "date_posted": _ago(x.get("footerPlaceholderLabel"), x.get("createdDate")), "locations_normalized": locs or [CITIES[city]],
                                "ai_work_arrangement": "Remote OK" if "remote" in (ph.get("location") or "").lower() else None, "job_type": "full-time",
                                "ctc": ctc, "pay_band_hidden": not disclosed, "experience": ph.get("experience") or "",
                                "exp_min": int(x["minimumExperience"]) if str(x.get("minimumExperience") or "").isdigit() else None,
                                "headcount": "", "headcount_n": None, "tagline": "",
                                "ab_reviews": int(float((x.get("ambitionBoxData") or {}).get("ReviewsCount") or 0)),
                                "ab_rating": (x.get("ambitionBoxData") or {}).get("AggregateRating"),
                            })
                        if len(jd) < 20:
                            break
                    time.sleep(random.uniform(1.0, 2.0))
                log(f"  naukri '{kw}': {len(out)} high-pay-band jobs so far")
        finally:
            b.close()
    log(f"naukri: {len(out)} jobs in the ₹25L+ salary bands (last {days} days)")
    return out
