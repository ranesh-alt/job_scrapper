# Build contract

Read this, `docs/SPEC.md`, `docs/DECISIONS.md`, `rules.json`, `mesa/schema.py`, `mesa/context.py` and `tests/cases.json` before writing code.
Project root: `C:\Users\Admin\Downloads\Hermes\job-scraper` (git repo, Windows, shell is git-bash).

## What we are building
A local tool that, every 6 hours, pulls fresh job posts from several job boards, runs the spec's eight checks on each, and once a day
produces a batch of 20 qualified openings (14-column sheet) plus a dashboard on http://localhost:8765.

```
sources (B)  ->  cheap checks 1-4 (A)  ->  JD fetch for survivors (B)  ->  enrichment + checks 5-7 (C)  ->  duplicate check + verdict (A)
     ->  data/jobs.json + data/run_health.json  ->  batch builder, ledger, export (D)  ->  server + dashboard (E)
```
The integrator (the parent session) owns `mesa/schema.py`, `mesa/context.py`, `mesa/pipeline.py`, `rules.json`, `tests/cases.json`, `docs/`, the scheduler and the final merge.

## Ownership (exclusive: do not edit files outside your list; edits elsewhere are discarded)
| Agent | Owns | Must expose |
|---|---|---|
| A rules | `mesa/rules.py`, `tests/test_rules.py` | see "A" below |
| B sources | `mesa/sources/**`, `mesa/login.py`, `tests/test_sources.py`, `tests/fixtures/sources/**` | see "B" |
| C enrichment | `mesa/enrich/**`, `tests/test_enrich.py`, `tests/fixtures/enrich/**` | see "C" |
| D batches | `mesa/batch.py`, `mesa/export.py`, `tests/test_batch.py` | see "D" |
| E dashboard | `server.py`, `index.html`, `mesa/api.py`, `tests/test_api.py`, `start.bat` | see "E" |

Everyone may write `docs/notes/<letter>.md` (their own file only). The old v1 modules in the root (`collector.py`, `linkedin.py`, `naukri.py`,
`cutshort.py`, `ats.py`, `ambitionbox.py`, `wfcompany.py`, `tracxn.py`, `targets.py`, `funding.py`, `sector.py` ...) are **read-only reference**:
copy working code out of them into your own module; do not import them at runtime and do not edit or delete them. `cache/*.json` holds
their lookups (LinkedIn company facts, AmbitionBox, Wellfound, Tracxn, the Mesa company list) and may be read and extended.
Proven per-board recipes: `C:\Users\Admin\AppData\Local\hermes\skills\software-development\job-board-api-scraper\references\*.md`.

## Rules for every agent
1. No rule values in code. Read them from `ctx.rules` (`rules.json`). If a rule is missing, note it in your notes file; do not invent it silently.
2. A check result is `schema.check(job, id, status, detail)` with status `pass | fail | unknown | review`. "Could not check" is `unknown`. The detail is one plain sentence a non-engineer can read (it is shown in the dashboard and the sheet's Notes).
3. Never fabricate data. Not found = `None` / `""` / "Not found". Never guess a salary, a date, a headcount or a funding stage.
4. Python 3.14, standard library plus `playwright` (Edge channel `msedge`), `openpyxl`, `numpy`. No pip installs. Run with `PYTHONIOENCODING=utf-8 python ...`.
5. Tests: stdlib `unittest`, offline (`Ctx(live=False)`), must pass with `python -m unittest tests.test_<yours> -v`. Load your section of `tests/cases.json` and pass every case; add your own cases in your test file. If you think a golden case is wrong, do not edit it: explain in your notes file.
6. Live network use while developing is rationed, because several agents share one IP and the boards block quickly:
   - B: at most 5 search pages and 5 job pages per board per test run. Stop at the first wall / captcha / 429 and record it.
   - C: use `cache/` first. At most 10 live pages per site in total, and at most 3 on Tracxn. LinkedIn job search belongs to B only.
   - A, D, E: no board traffic at all. E may only talk to its own localhost server; D's link check is tested against a local stub server.
7. Accounts: never type, read, print, store or ask for a password, cookie or 2FA code. Signed-in sessions exist only as a browser profile folder under `profiles/<site>/` that the owner creates himself with `python -m mesa.login <site>`. If a board needs sign-in and no profile exists, the adapter returns status `needs_login`.
8. Git: commit your own paths only, small commits, no push/stash/reset/rebase:  `git add <your paths> && git -c user.name="agent-<letter>" -c user.email="dev@local" commit -m "<letter>: ..." -- <your paths>`. If the index is locked, wait a few seconds and retry.
9. Write `docs/notes/<letter>.md`: what you built, how to run it, deviations from this contract, questions for other agents, known gaps and anything untested. Before you finish, read the other agents' notes files that exist and answer questions addressed to you.
10. Finish by running your tests and printing the real output. Report failures and gaps plainly; a known gap reported honestly is better than a claim of done.
11. Windows notes: `taskkill /F /PID <pid>` (single slash); pass native paths (`C:/Users/...`) to python/git; do not use `/tmp`.

## Verdict (computed by A's `finalize`)
- any check `fail` -> `rejected` (checks stop at the first failure; `reject_reason` = that detail)
- else any check `review` -> `review` (human review queue; not eligible for a batch)
- else -> `qualified`. `unknown` checks are allowed but each adds a line to `notes` (e.g. "Headcount not verified", "Education not checked").

## A. Rules engine  (`mesa/rules.py`)
```python
match_title(title, rules) -> {"status": "pass"|"fail"|"review", "role_id", "role", "family", "n", "phrase", "why": None|"no_match"|"exclude"|"above_range", "detail", "review_flags": [..]}
level_of(title, years_min, role_id, rules) -> "Junior"|"Mid"|"Senior"
parse_years(text) -> int | None                      # minimum years of experience asked
parse_ctc(text, rules, hidden_band=None) -> {"listed": bool, "min_lpa", "max_lpa", "display"}
locate(locations_raw, rules, extra_text="") -> {"status", "locations": [...], "work_mode": "Remote"|"Hybrid"|"On-site"|"Not stated", "detail"}
work_mode_from_text(text) -> "Remote"|"Hybrid"|"On-site"|None      # explicit phrases only ("remote teams" is not remote)
norm_company(name) -> str ;  dedupe_key(company, title) -> str
apply_cheap_checks(job, ctx) -> job      # checks title, age, location, ctc in that order; stops at the first fail; sets role_id, role, family, level, locations, work_mode, age_days, ctc, dedupe_key
recheck_with_jd(job, ctx) -> job         # after the JD is fetched: Business Analyst rule, years_min + level from the JD, CTC found in JD text, work mode from JD
check_duplicate(job, seen_keys: set, ledger_openings: dict) -> job   # same dedupe_key earlier in this run or in the ledger -> fail
finalize(job) -> job                     # verdict, reject_reason, notes (CTC not listed, unknown checks, review reasons, repost, relative post date)
```
Matching: whole words/phrases, case-insensitive, apostrophes and hyphens ignored; longest phrase wins, then lower row number. Excludes and above-range terms beat includes. `quality_guards` and `seniority.review_terms` give `review`, not `fail`. Port the tested salary parsing from v1 (`collector.parse_pay`, `linkedin.find_pay`, `linkedin.clean_pay`) and its golden cases.

## B. Sources  (`mesa/sources/`, `mesa/login.py`)
```python
mesa.sources.ADAPTERS                      # {board key: module}; keys are rules.json > boards
adapter.fetch(ctx) -> {"key", "status": "ok"|"partial"|"blocked"|"needs_login"|"error", "reason": str, "jobs": [raw job via schema.new_job], "stats": {"searches", "pages", "cards", "logged_in": bool, "seconds"}}
adapter.fetch_details(jobs, ctx) -> {"read": int, "skipped": int, "status", "reason"}   # fills description, description_complete, experience_text, ctc_text, work_mode_hint, is_repost, original_posted_at, company_hints for these jobs, within the pacing budget; a no-op when the listing already carried the full JD
mesa.sources.run(ctx, only=None) -> {key: result}        # runs boards one after another; one board failing never stops the others
mesa.sources.details(jobs, ctx) -> {key: stats}          # dispatches by job["source"]
mesa.sources.session.open(site, ctx, headless=True)      # context manager -> (page, logged_in). Uses profiles/<site>/ when it exists (persistent Edge context), else a fresh logged-out context
mesa.sources.session.is_blocked(page) -> str | None      # reason when the page is a login wall, captcha, checkpoint or rate-limit page
python -m mesa.login <site>                              # opens a visible Edge window on the site's sign-in page using profiles/<site>/, waits for the owner to sign in and close it, then prints only "signed in: yes/no"
```
Boards: wellfound, iimjobs, linkedin, instahyre, cutshort, naukri, ycombinator, company_board (Greenhouse / Lever / Ashby boards listed in `cache/ats_boards.json`).
Use the spec's four boolean strings (`rules.boolean_strings`) on LinkedIn and Naukri, `f_TPR=r604800` on LinkedIn, the allowed cities plus remote-India, and every board's own 7-day / newest filter. Search the role titles of all 10 roles (v1 searched an older, narrower list).
All pacing comes from `ctx.pace(site, logged_in)` and `ctx.spend(site, kind, n, logged_in)`; when `spend` returns False, stop that board with status `partial`. On any wall, captcha, checkpoint or 429: stop that board for the run, status `blocked`, never retry around it.
Known facts from v1 (verify, do not assume): logged-out LinkedIn search works through headless Edge but walls after sustained use, ignores the `f_WT` work-mode filter, and often walls job and company pages; Naukri's JSON must be read from the page's own `/jobapi/v3/search` response; Wellfound and YC work over plain HTTP; Cutshort works over plain HTTP; Instahyre shows no post date logged-out; IIMJobs search shows nothing logged-out. Signed-in code paths cannot be tested until the owner signs in: build them only as far as you can verify, and list exactly what remains untested.
Post dates: `posted_precision` must be honest. Capture repost markers ("Reposted 2 days ago") into `is_repost`.

## C. Enrichment  (`mesa/enrich/`)
```python
mesa.enrich.education.assess(description, complete, rules) -> {"outcome", "label", "evidence"}
mesa.enrich.company.profile(job, ctx) -> company_profile dict (schema.EVALUATED_FIELDS)     # merges board hints + caches; never guesses
mesa.enrich.company.lookup(jobs, ctx) -> stats        # bounded live lookups for companies still missing headcount / funding / description
mesa.enrich.company.assess(profile, rules) -> (status, detail, notes)
mesa.enrich.agency.assess(job, profile, ctx) -> {"signals": [...], "website_checked", "website_sells_hiring", "status", "detail"}
mesa.enrich.run(jobs, ctx) -> stats                   # for each job: sets education, company_profile, agency and records checks "education", "company", "agency"
```
Company: keep startups and new-age founder-led companies up to `company.max_headcount`, plus `company.scaled_startups` at any size; fail `company.legacy_or_mnc` (whole-name match at a word boundary: "Ola" must not match "Olatech", "Citi" not "Citizen", "Hero" not "Hero Vired"), `drop_company_types`, `legacy_industries`, and companies founded before `min_founded_year` that are not scaled startups. Nothing verified = `unknown`. Headcount band uses `rules.headcount_bands` and records its source (LinkedIn, AmbitionBox, Wellfound, Tracxn, board). Funding stage maps onto `rules.funding_stages` (Series E and later, or pre-IPO = "Late stage"); record source and URL. `on_mesa_list` comes from `cache/target_companies.json`.
Agency: the spec's two-of-five rule exactly (`rules.agency`). One signal -> fetch the company website once (cached) and decide; if it cannot be fetched -> `review`.
Education: per `rules.education`; evidence = the sentence that decided it. Beware "master" as a verb, "graduate" inside "post-graduate", and MBA mentioned about someone other than the candidate.
Reuse v1's lookups and caches (LinkedIn company pages, AmbitionBox, Wellfound company pages, Tracxn). Tracxn throttles after about 15 pages and its page addresses must be found by search, which is unreliable unattended: design for partial funding coverage and say "Not found" otherwise.

## D. Batches and export  (`mesa/batch.py`, `mesa/export.py`)
```python
Ledger(path=None)                              # data/ledger.json ; .has(key) .add(batch_id, job) .openings
build_batch(jobs, ctx, batch_id=None) -> batch # draft; does not touch the ledger. batch_id defaults to "BATCH-<sourcing day>"; rebuilding a draft replaces it; a shipped batch is immutable and a second batch that day is "BATCH-<day>-2"
ship_batch(batch_id, ctx) -> batch             # marks shipped and writes its openings to the ledger
list_batches(ctx) / load_batch(batch_id, ctx)
check_links(jobs, ctx) -> {job id: {"ok": bool, "status": int|None, "detail"}}     # one polite GET per link; a dead link removes the job from the draft and the next candidate takes its place
to_rows(jobs) -> [header] + rows               # exactly rules.output_columns, sorted by posted date, newest first
to_csv(jobs) -> str (UTF-8 BOM) ; to_tsv(jobs) -> str ; to_xlsx(jobs, path)
python -m mesa.batch build|ship <id>|show <id>|export <id> --csv|--xlsx <path>
```
Selection: only `qualified` jobs not in the ledger; one row per `dedupe_key`; prefer jobs with no `unknown` checks, then newer; enforce `batch.max_per_board`, `batch.max_per_company`, `batch.min_boards`. If 20 cannot be reached, relax nothing silently: return what qualifies with `complete: false` and a plain `shortfall_reason` (e.g. "14 of 20: only 3 boards returned qualified jobs"). The batch stores why each board contributed what it did.
Row values: see `tests/cases.json > output_row`. Notes column = `"; ".join(job["notes"])`.

## E. Server and dashboard  (`server.py`, `mesa/api.py`, `index.html`)
Stdlib `http.server` on 127.0.0.1:8765 (develop on 8766 with `MESA_DATA_DIR=tests/fixtures/data` so the owner's running v1 server is not disturbed until integration). Keep Mesa branding from v1 (`assets/mesa-logo.png`, header `#0b1818`, lime `#d9e38a`); the v1 page is your starting point for look and feel, saved as `legacy/index_v1.html` before you replace it.
```
GET  /api/jobs            -> data/jobs.json           GET /api/health -> data/run_health.json      GET /api/rules -> roles, cities, output columns, boards, batch settings
GET  /api/batches         -> list                      GET /api/batch/<id> -> batch
GET  /api/batch/<id>/export.csv | export.xlsx | export.tsv
POST /api/batch/build     -> mesa.batch.build_batch    POST /api/batch/<id>/ship -> mesa.batch.ship_batch
POST /api/refresh         -> starts mesa.pipeline.run() in a thread (import lazily; the module arrives at integration) ;  GET /api/status -> progress
```
Views: **Today's batch** (the 20 rows exactly as the sheet, complete / shortfall banner, board mix, "Open in Google Sheets" (copy TSV + open sheets.new), CSV, XLSX, Ship), **All qualified jobs** (filters: 10 roles with Founder's Office and Chief of Staff visible as their own entries, level, city, work mode, education, funding stage, source board, posted within, on Mesa list, CTC listed), **Review queue** (why each needs a human look), **Rejected** (grouped by the failed check, with counts), **Run health** (per board: status, reason, counts, signed in or not; the funnel from scraped to qualified).
Each job row shows: role title, company, one-line company description, role, level, location + work mode, posted date + age, CTC exactly as listed or "Not listed", education asked, headcount band, funding stage, source board, link, notes, and on expand the eight checks with status and detail. No pay estimates, no confidence percentages. `unknown` must look different from `pass`.
No external requests from the page except company logos. Escape every value (job text is untrusted). Static assets only from `assets/` (no path traversal).
