"""The job record every module shares, the order of the checks, and file locations.

This file is the contract. Change it only through the integrator (see docs/CONTRACT.md).
A job is a plain dict so it serialises to JSON unchanged.
"""
import json, os, re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES_FILE = ROOT / "rules.json"
CACHE = Path(os.environ.get("MESA_CACHE_DIR") or ROOT / "cache")                                          # lookups that are slow or rate-limited; safe to keep between runs
DATA = Path(os.environ.get("MESA_DATA_DIR") or ROOT / "data")    # published results; tests point this at a temp folder
FIXTURES = ROOT / "tests" / "fixtures"

JOBS_FILE = "jobs.json"            # {"generated_at", "today", "jobs": [job, ...]}  every job that reached the checks, with its verdict
HEALTH_FILE = "run_health.json"    # {"started_at", "finished_at", "boards": {key: source result without jobs}, "funnel": {...}, "errors": [...]}
LEDGER_FILE = "ledger.json"        # {"openings": {dedupe_key: {"batch_id", "company", "title", "url", "first_shipped"}}}
BATCH_DIR = "batches"              # batches/<batch_id>.json  {"batch_id", "created_at", "complete", "shortfall_reason", "boards", "jobs": [...]}

# ---- the eight checks, in the order the spec runs them (cheapest first) ----
CHECKS = [
    ("title",     "Title matches a role in the keyword map and hits no exclude keyword"),
    ("age",       "Posted 0-7 days ago"),
    ("location",  "Location is an allowed city or remote in India"),
    ("ctc",       "Listed CTC is 20 LPA or higher, or not listed"),
    ("education", "JD asks for a Master's or MBA, or Bachelor's + Master's"),
    ("company",   "Company is a startup with up to 1,000 employees"),
    ("agency",    "Company is not a staffing or recruiting agency"),
    ("duplicate", "Not already in this batch or an earlier batch"),
]
CHECK_IDS = [c for c, _ in CHECKS]
CHEAP_CHECKS = CHECK_IDS[:4]      # need only what a search-result card gives
STATUSES = ("pass", "fail", "unknown", "review")
#   pass    = checked and fine
#   fail    = checked and breaks the rule -> job is rejected
#   unknown = could not be checked (e.g. JD not readable). Allowed into a batch only with a note; never shown as a pass.
#   review  = borderline by the spec's own wording (one agency signal, Business Analyst, quality guard) -> human review queue
VERDICTS = ("qualified", "review", "rejected")

RAW_FIELDS = {   # what a source adapter must return for every job (missing value = None, "" or [])
    "id": "'<board key>:<board's job id>' - stable across runs",
    "source": "board key from rules.json > boards",
    "url": "direct link to the original post",
    "title": "exact title from the post",
    "company": "company name as shown on the post",
    "company_url": "the board's page for the company, if any",
    "locations_raw": "list of location strings exactly as posted",
    "posted_at": "YYYY-MM-DD or None",
    "posted_precision": "'exact' (board gave a date) | 'relative' (derived from '3 days ago') | 'unknown'",
    "is_repost": "True / False / None when the board does not say",
    "original_posted_at": "YYYY-MM-DD of the first posting when the board shows it, else None",
    "ctc_text": "salary exactly as listed, '' when not listed",
    "ctc_hidden_band": "e.g. '25L+' when a board's salary filter proves a band but the figure is hidden, else None",
    "description": "full JD text, '' until fetched",
    "description_complete": "True only when the whole JD was read",
    "work_mode_hint": "'Remote' | 'Hybrid' | 'On-site' from a structured board field only, else None",
    "experience_text": "experience exactly as listed, else ''",
    "applicants": "applicant count text if shown, else ''",
    "logo": "company logo URL or None",
    "company_hints": "dict of anything the board says about the company: headcount, size_band, founded, industry, company_type, funding_stage, raised_usd, about, website, open_roles, hiring_for_client",
    "fetched_at": "ISO timestamp (UTC) of this fetch",
}
EVALUATED_FIELDS = {   # added by mesa.rules and mesa.enrich
    "role_id": "rules.json role id", "role": "role name (one of the 10)", "family": "role family", "level": "Junior | Mid | Senior",
    "locations": "allowed canonical cities this job is open in, 'Remote' included when it applies",
    "work_mode": "Remote | Hybrid | On-site | Not stated",
    "age_days": "whole days between posted_at and the sourcing day",
    "years_min": "minimum years of experience asked, or None",
    "ctc": "{'listed': bool, 'min_lpa': float|None, 'max_lpa': float|None, 'display': 'as listed' or 'Not listed'}",
    "education": "{'outcome': masters_required|masters_preferred|bachelors_and_masters|bachelors_only|not_stated|not_checked, 'label': text for the sheet, 'evidence': JD sentence}",
    "company_profile": "{'name', 'headcount', 'headcount_band', 'headcount_source', 'founded', 'company_type', 'industry', 'funding_stage', 'raised_usd', 'latest_round', "
                       "'latest_round_date', 'investors', 'funding_source', 'funding_url', 'about', 'about_long', 'website', 'on_mesa_list', 'scaled_startup', 'legacy_or_mnc'}",
    "agency": "{'signals': [{'id': name|industry|jd|many_roles|website, 'detail': str}], 'website_checked': bool, 'website_sells_hiring': bool|None}",
    "checks": "list of {'id', 'status', 'detail'} in CHECKS order (only the checks that ran)",
    "verdict": "qualified | review | rejected",
    "reject_reason": "detail of the first failed check, else ''",
    "notes": "list of short strings for the sheet's Notes column (borderline points, missing CTC, unverified fields)",
    "dedupe_key": "normalised 'company|title' - same opening on two boards has the same key",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_ist():
    """The sourcing day. Mesa works in India time."""
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def new_job(source, job_id, url, title, company, **kw):
    """Build a raw job with every RAW field present. Adapters must use this so no field is ever missing."""
    j = {"id": f"{source}:{job_id}", "source": source, "url": url, "title": (title or "").strip(), "company": (company or "").strip(),
         "company_url": None, "locations_raw": [], "posted_at": None, "posted_precision": "unknown", "is_repost": None, "original_posted_at": None,
         "ctc_text": "", "ctc_hidden_band": None, "description": "", "description_complete": False, "work_mode_hint": None,
         "experience_text": "", "applicants": "", "logo": None, "company_hints": {}, "fetched_at": now_iso()}
    unknown = set(kw) - set(j)
    if unknown:
        raise KeyError(f"not a raw job field: {sorted(unknown)}")
    j.update(kw)
    return j


def check(job, check_id, status, detail):
    """Record one check result on a job (replaces an earlier result for the same check)."""
    assert check_id in CHECK_IDS and status in STATUSES, (check_id, status)
    job["checks"] = [c for c in job.get("checks", []) if c["id"] != check_id] + [{"id": check_id, "status": status, "detail": detail}]
    job["checks"].sort(key=lambda c: CHECK_IDS.index(c["id"]))
    return job


def status_of(job, check_id):
    return next((c["status"] for c in job.get("checks", []) if c["id"] == check_id), None)


def read_json(path, default=None):
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def write_json(path, obj):
    """Atomic write so a crash or a concurrent reader never sees half a file."""
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load_rules():
    return json.loads(RULES_FILE.read_text(encoding="utf-8"))
