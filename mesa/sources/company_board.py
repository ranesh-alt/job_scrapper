"""Company careers pages: the public Greenhouse / Lever / Ashby job-board JSON of the startups listed in cache/ats_boards.json.

One request per board returns every open job with its full description and an exact publish time, so fetch_details is a no-op.
These boards have no date or place filter, so two pre-filters are applied here (both from rules.json, both counted in stats):
  - only jobs whose location names India, an allowed city or a remote pattern   (stats.outside_india)
  - only jobs published within post_age.max_days                                (stats.older_than_window)
The company name is the one stored with the board in cache/ats_boards.json.
"""
import json
from datetime import date, timedelta
from pathlib import Path

from .. import schema
from . import common

KEY = "company_board"
URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}?includeCompensation=true",
}
WORK_MODE = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site", "on-site": "On-site"}


def boards(ctx):
    """[(company name, ats, slug)] from cache/ats_boards.json."""
    d = schema.read_json(Path(ctx.cache) / "ats_boards.json", {}) or {}
    return [(v.get("name") or k, ats, slug) for k, v in sorted(d.items()) for ats, slug in (v.get("boards") or []) if ats in URLS]


def parse_board(ats, slug, company, data):
    """Normalise one board's JSON to raw jobs (no filtering here)."""
    jobs = []
    if ats == "greenhouse":
        for x in (data or {}).get("jobs") or []:
            pub = x.get("first_published")
            j = schema.new_job(
                KEY, f"greenhouse-{slug}-{x.get('id')}", x.get("absolute_url"), x.get("title"), company,
                company_url=f"https://job-boards.greenhouse.io/{slug}", locations_raw=[s for s in [(x.get("location") or {}).get("name", "").strip()] if s],
                posted_at=common.iso_day(pub), posted_precision="exact" if common.iso_day(pub) else "unknown",
                description=common.to_text(common._html.unescape(x.get("content") or "")))
            if common.iso_day(x.get("updated_at")) and common.iso_day(x.get("updated_at")) != j["posted_at"]:
                j["company_hints"]["board_updated_at"] = common.iso_day(x.get("updated_at"))
            jobs.append(j)
    elif ats == "lever":
        for x in data if isinstance(data, list) else []:
            cats = x.get("categories") or {}
            sr, pay = x.get("salaryRange") or {}, ""
            if sr.get("min"):
                pay = f"{sr.get('currency', '')} {sr['min']}-{sr.get('max', '')} per {sr.get('interval', '')}".strip()
            lists = "\n".join(f"{l.get('text', '')}\n{common.to_text(l.get('content', ''))}" for l in x.get("lists") or [])
            desc = "\n".join(s for s in [(x.get("descriptionPlain") or "").strip(), lists.strip(), (x.get("additionalPlain") or "").strip()] if s)
            jobs.append(schema.new_job(
                KEY, f"lever-{slug}-{x.get('id')}", x.get("hostedUrl"), x.get("text"), company, company_url=f"https://jobs.lever.co/{slug}",
                locations_raw=[s for s in (cats.get("allLocations") or [cats.get("location") or ""]) if s],
                posted_at=common.epoch_day(x.get("createdAt")), posted_precision="exact" if x.get("createdAt") else "unknown",
                ctc_text=pay, description=desc, work_mode_hint=WORK_MODE.get((x.get("workplaceType") or "").lower())))
    elif ats == "ashby":
        for x in (data or {}).get("jobs") or []:
            if x.get("isListed") is False:
                continue
            locs = [x.get("location") or ""] + [(s.get("location") or "") for s in x.get("secondaryLocations") or []]
            comp = x.get("compensation") or {}
            pay = (comp.get("compensationTierSummary") or "") if x.get("shouldDisplayCompensationOnJobPostings", True) else ""
            jobs.append(schema.new_job(
                KEY, f"ashby-{slug}-{x.get('id')}", x.get("jobUrl"), x.get("title"), company, company_url=f"https://jobs.ashbyhq.com/{slug}",
                locations_raw=[s for s in locs if s], posted_at=common.iso_day(x.get("publishedAt")),
                posted_precision="exact" if common.iso_day(x.get("publishedAt")) else "unknown", ctc_text=pay,
                description=(x.get("descriptionPlain") or "").strip() or common.to_text(x.get("descriptionHtml") or ""),
                work_mode_hint=WORK_MODE.get((x.get("workplaceType") or "").lower())))
    for j in jobs:
        j["description_complete"] = bool(j["description"])
    return [j for j in jobs if j["title"] and j["url"]]


def keep(job, ctx):
    """'' to keep, else why this job is left out before the checks (see module docstring)."""
    if not common.india_or_remote(" | ".join(job["locations_raw"]), ctx.rules):
        return "outside_india"
    if job["posted_at"] and date.fromisoformat(job["posted_at"]) < ctx.today - timedelta(days=ctx.rules["post_age"]["max_days"]):
        return "older_than_window"
    return ""


def _fetch(run):
    run.stats.update({"boards": 0, "outside_india": 0, "older_than_window": 0, "board_errors": 0})

    def one(item):
        company, ats, slug = item
        run.load("pages")
        try:
            body = common.http_get(URLS[ats].format(s=slug), run.ctx)
            data = json.loads(body) if body else None
        except (common.Blocked, common.Offline):
            raise
        except Exception as e:                         # one company's board being down is not a board-wide failure
            run.stats["board_errors"] += 1
            run.notes.append(f"{ats}/{slug}: {e.__class__.__name__}")
            return
        common.dump(f"ats_{ats}_{slug}.json", body or "")
        run.stats["boards"] += 1
        for j in parse_board(ats, slug, company, data):
            why = keep(j, run.ctx)
            if why:
                run.stats[why] += 1
            else:
                run.add(j)
    common.rotating(run, boards(run.ctx), one)
    run.log(f"{run.stats['boards']} boards -> {len(run.jobs)} India jobs inside the window")


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def fetch_details(jobs, ctx):
    return common.noop_details(jobs)
