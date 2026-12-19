"""Company careers pages: the public Greenhouse / Lever / Ashby job-board JSON of the startups listed in cache/ats_boards.json.

One request per board (budget kind 'pages') returns every open job with its full description and an exact publish time, so
fetch_details is a no-op. Every open job of every listed company is read, so no role is unsearchable here.
These boards have no date or place filter, so two pre-filters are applied here (both from rules.json, both counted in stats):
  - only jobs whose location names India, an allowed city or a remote pattern   (stats.outside_india)
  - only jobs published within post_age.max_days                                (stats.older_than_window)
The company name is the one stored with the board in cache/ats_boards.json.

Blocks are kept per provider: an HTTP 429 from Lever stops the Lever boards (block memory key 'company_board:lever') and leaves
Greenhouse and Ashby running. A 401 / 403 on one company's board is that company's private board, not a block.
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
ERRORS_IN_A_ROW = 3        # this many boards in a row failing with an error other than 'not found' stops the run (network down)


def boards(ctx):
    """[(company name, ats, slug)] from cache/ats_boards.json."""
    d = common.read_json_safe(Path(ctx.cache) / "ats_boards.json", {})
    out = []
    for k, v in sorted(d.items()) if isinstance(d, dict) else []:
        for b in (v.get("boards") or []) if isinstance(v, dict) else []:
            if isinstance(b, (list, tuple)) and len(b) == 2 and b[0] in URLS:
                out.append((v.get("name") or k, b[0], b[1]))
    return out


def _greenhouse(slug, company):
    def build(x):
        pub = common.iso_day(x.get("first_published"))
        j = schema.new_job(
            KEY, f"greenhouse-{slug}-{x['id']}", x.get("absolute_url"), str(x.get("title") or "").strip(), company,
            company_url=f"https://job-boards.greenhouse.io/{slug}", locations_raw=[s for s in [(x.get("location") or {}).get("name", "").strip()] if s],
            posted_at=pub, posted_precision="exact" if pub else "unknown",
            description=common.to_text(common._html.unescape(x.get("content") or "")))
        upd = common.iso_day(x.get("updated_at"))
        if upd and upd != j["posted_at"]:
            j["company_hints"]["board_updated_at"] = upd
        return j
    return build


def _lever(slug, company):
    def build(x):
        cats = x.get("categories") or {}
        sr, pay = x.get("salaryRange") or {}, ""
        if sr.get("min"):
            pay = f"{sr.get('currency', '')} {sr['min']}-{sr.get('max', '')} per {sr.get('interval', '')}".strip()
        lists = "\n".join(f"{l.get('text', '')}\n{common.to_text(l.get('content', ''))}" for l in x.get("lists") or [])
        desc = "\n".join(s for s in [(x.get("descriptionPlain") or "").strip(), lists.strip(), (x.get("additionalPlain") or "").strip()] if s)
        posted = common.epoch_day(x.get("createdAt"))
        return schema.new_job(
            KEY, f"lever-{slug}-{x['id']}", x.get("hostedUrl"), str(x.get("text") or "").strip(), company, company_url=f"https://jobs.lever.co/{slug}",
            locations_raw=[s for s in (cats.get("allLocations") or [cats.get("location") or ""]) if s],
            posted_at=posted, posted_precision="exact" if posted else "unknown",
            ctc_text=pay, description=desc, work_mode_hint=WORK_MODE.get(str(x.get("workplaceType") or "").lower()))
    return build


def _ashby(slug, company):
    def build(x):
        if x.get("isListed") is False:
            return None
        locs = [x.get("location") or ""] + [(s.get("location") or "") for s in x.get("secondaryLocations") or []]
        comp = x.get("compensation") or {}
        pay = (comp.get("compensationTierSummary") or "") if x.get("shouldDisplayCompensationOnJobPostings", True) else ""
        posted = common.iso_day(x.get("publishedAt"))
        return schema.new_job(
            KEY, f"ashby-{slug}-{x['id']}", x.get("jobUrl"), str(x.get("title") or "").strip(), company, company_url=f"https://jobs.ashbyhq.com/{slug}",
            locations_raw=[s for s in locs if s], posted_at=posted, posted_precision="exact" if posted else "unknown", ctc_text=pay,
            description=(x.get("descriptionPlain") or "").strip() or common.to_text(x.get("descriptionHtml") or ""),
            work_mode_hint=WORK_MODE.get(str(x.get("workplaceType") or "").lower()))
    return build


def parse_board(ats, slug, company, data, skipped=None):
    """Normalise one board's JSON to raw jobs (no filtering here). A malformed posting is skipped and described in `skipped`."""
    if ats == "greenhouse":
        items, build = (data or {}).get("jobs") if isinstance(data, dict) else None, _greenhouse(slug, company)
    elif ats == "lever":
        items, build = data if isinstance(data, list) else None, _lever(slug, company)
    elif ats == "ashby":
        items, build = (data or {}).get("jobs") if isinstance(data, dict) else None, _ashby(slug, company)
    else:
        return []
    jobs = common.each_card(items or [], build, skipped)
    for j in jobs:
        j["description_complete"] = bool(j["description"])
    return jobs


def keep(job, ctx):
    """'' to keep, else why this job is left out before the checks (see module docstring)."""
    if not common.india_or_remote(" | ".join(job["locations_raw"]), ctx.rules):
        return "outside_india"
    posted = common.valid_day(job["posted_at"])
    if posted and date.fromisoformat(posted) < ctx.today - timedelta(days=ctx.rules["post_age"]["max_days"]):
        return "older_than_window"
    return ""


def _fetch(run):
    run.stats.update({"boards": 0, "outside_india": 0, "older_than_window": 0, "board_errors": 0, "boards_gone": 0})
    paused = {}                                          # provider -> reason, for this run
    errors = 0

    def one(item):
        nonlocal errors
        company, ats, slug = item
        site = f"{KEY}:{ats}"
        if ats not in paused:
            why = common.block_reason(site, run.ctx)
            if why:
                paused[ats] = why
                run.notes.append(f"{ats}: {why}")
        if ats in paused:
            return
        run.load("pages")
        try:
            body = common.http_get(URLS[ats].format(s=slug), run.ctx)
            if not body:                                # 404: the company closed this board
                run.stats["boards_gone"] += 1
                errors = 0
                return
            data = json.loads(body)
        except common.Offline:
            raise
        except common.Blocked as e:
            if e.status == 429 or e.status is None:     # rate limit or a captcha page: leave this provider alone
                common.record_block(site, run.ctx, str(e))
                paused[ats] = str(e)
                run.notes.append(f"{ats}: blocked ({e}); its boards are left alone")
            else:                                       # 401 / 403 on one board: private or removed
                run.stats["board_errors"] += 1
            return
        except Exception as e:                          # one company's board being down is not a board-wide failure
            run.stats["board_errors"] += 1
            run.notes.append(f"{ats}/{slug}: {e.__class__.__name__}")
            errors += 1
            if errors >= ERRORS_IN_A_ROW:
                raise RuntimeError(f"{errors} company boards in a row could not be read (last: {e.__class__.__name__}); stopped")
            return
        errors = 0
        run.dump(f"ats_{ats}_{slug}.json", body)
        run.stats["boards"] += 1
        jobs = parse_board(ats, slug, company, data, run.skipped)
        if jobs:
            run.nonempty += 1
        for j in jobs:
            why = keep(j, run.ctx)
            if why:
                run.stats[why] += 1
            else:
                run.add(j)
    plan = boards(run.ctx)
    if not plan:
        raise RuntimeError("cache/ats_boards.json lists no company boards")
    common.rotating(run, plan, one)
    if paused and len(paused) == len({a for _, a, _ in plan}):
        raise common.Cooldown("every provider is being left alone: " + "; ".join(f"{a}: {w}" for a, w in sorted(paused.items())))
    run.log(f"{run.stats['boards']} boards -> {len(run.jobs)} India jobs inside the window")


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def fetch_details(jobs, ctx):
    return common.noop_details(jobs)
