"""Enrichment: checks 5 (education), 6 (company) and 7 (agency) for jobs that passed the four cheap checks.

run(jobs, ctx) sets job["education"], job["company_profile"], job["agency"] on every job and records the three checks,
in that order, with schema.check. See docs/CONTRACT.md section C and docs/notes/C.md.
"""
from collections import Counter

from .. import schema
from . import agency, company, education

__all__ = ["run", "education", "company", "agency"]


NOTE_MESA = "On Mesa list"
NOTE_AGENCY_CLEARED = "Agency doubt cleared: "


def _note(job, text):
    notes = job.setdefault("notes", [])
    if text and text not in notes:
        notes.append(text)


def _drop_own_notes(job):
    """A re-run must not leave last run's notes behind."""
    if job.get("notes"):
        job["notes"] = [n for n in job["notes"] if n != NOTE_MESA and not n.startswith(NOTE_AGENCY_CLEARED)]


def run(jobs, ctx):
    """For each job: education, company profile + check, agency check. Returns stats: counts per outcome, lookups made, cache hits.
    When ctx.live, companies still missing headcount / funding / description are looked up first (bounded by rules.pacing), but only for
    jobs that have not already failed on education, and the agency website visit is skipped for jobs that already failed.
    Never raises for one bad job or company: every failure, including every failed or blocked lookup, is a line in stats["errors"]."""
    rules = ctx.rules
    stats = {"jobs": len(jobs), "education": Counter(), "company": Counter(), "agency": Counter(), "lookups": None, "lookups_made": 0,
             "cache_hits": 0, "companies": 0, "headcount_found": 0, "funding_found": 0, "about_found": 0, "errors": []}
    for job in jobs:
        _drop_own_notes(job)
        try:
            edu = education.assess(job.get("description") or "", bool(job.get("description_complete")), rules, company=job.get("company"))
        except Exception as e:                     # one odd JD must not stop the run
            edu = {"outcome": "not_checked", "label": education.LABELS["not_checked"], "evidence": ""}
            stats["errors"].append(f"education {job.get('id')}: {type(e).__name__}: {e}"[:200])
        job["education"] = edu
        schema.check(job, "education", education.status(edu["outcome"], rules), education.detail(edu))
        stats["education"][edu["outcome"]] += 1
    if ctx.live:
        alive = [j for j in jobs if schema.status_of(j, "education") != "fail"]
        try:
            stats["lookups"] = company.lookup(alive, ctx)
            stats["lookups_made"] = stats["lookups"].get("lookups_made", 0)
            stats["errors"] += [f"lookup: {e}"[:240] for e in stats["lookups"].get("errors", [])]      # every lookup failure reaches run health
        except Exception as e:
            stats["errors"].append(f"lookup stopped: {type(e).__name__}: {e}"[:200])
    seen = {}
    for job in jobs:
        try:
            prof = company.profile(job, ctx)
            status, detail, notes = company.assess(prof, rules)
            if status == "unknown":                # goes to the review queue: tell the reviewer what was tried and what was found
                try:
                    status, detail, notes = company.assess(prof, rules, trail=company.lookup_trail(job, ctx))
                except Exception as e:
                    stats["errors"].append(f"company trail {job.get('id')}: {type(e).__name__}: {e}"[:200])
        except Exception as e:
            prof = dict.fromkeys(company.PROFILE_KEYS); prof["name"] = job.get("company")
            status, detail, notes = "unknown", "Company could not be checked (internal error).", ["Company not checked"]
            stats["errors"].append(f"company {job.get('id')}: {type(e).__name__}: {e}"[:200])
        job["company_profile"] = prof
        schema.check(job, "company", status, detail)
        stats["company"][status] += 1
        # mesa.rules.finalize copies the detail of every 'unknown' and 'review' check into the notes itself ("Headcount not verified: ..."),
        # so only the notes it cannot know about are added here.
        if prof.get("on_mesa_list"):
            _note(job, NOTE_MESA)
        k = company.names.key(job.get("company") or "")
        if k not in seen:
            seen[k] = prof
            stats["headcount_found"] += bool(prof.get("headcount") is not None or prof.get("headcount_band"))
            stats["funding_found"] += bool(prof.get("funding_stage"))
            stats["about_found"] += bool(prof.get("about"))
            try:
                stats["cache_hits"] += bool(company.cached(job, ctx))      # companies for which at least one cache had a record
            except Exception:
                pass
        failed = "fail" in (schema.status_of(job, "education"), status)
        try:
            ag = agency.assess(job, prof, ctx, fetch=not failed)
        except Exception as e:
            ag = {"signals": [], "website_checked": False, "website_sells_hiring": None, "status": "unknown", "detail": "Agency check could not be run (internal error)."}
            stats["errors"].append(f"agency {job.get('id')}: {type(e).__name__}: {e}"[:200])
        job["agency"] = {k2: ag[k2] for k2 in ("signals", "website_checked", "website_sells_hiring")}
        schema.check(job, "agency", ag["status"], ag["detail"])
        stats["agency"][ag["status"]] += 1
        if ag["status"] == "pass" and ag["signals"]:
            _note(job, NOTE_AGENCY_CLEARED + ag["detail"])
    stats["companies"] = len(seen)
    for k in ("education", "company", "agency"):
        stats[k] = dict(stats[k])
    return stats
