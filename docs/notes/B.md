# B. Sources: notes (19 Dec 2026)

## What was built
| File | What it does |
|---|---|
| `mesa/sources/__init__.py` | `ADAPTERS`, `run(ctx, only=None)`, `details(jobs, ctx)` |
| `mesa/sources/common.py` | polite HTTP, budget / block / error handling (`run_fetch`, `run_details`), date helpers, search-term builders from `rules.json`, rotation cursor |
| `mesa/sources/session.py` | `open(site, ctx, headless=True)` -> `(page, logged_in)`, `is_blocked(page)`, `visit(page, url)` |
| `mesa/sources/<board>.py` | one adapter per board: `fetch(ctx)`, `fetch_details(jobs, ctx)` |
| `mesa/sources/__main__.py` | rationed live run that prints a per-board summary |
| `mesa/login.py` | `python -m mesa.login <site>`: visible Edge window on the sign-in page, prints only `signed in: yes` / `signed in: no` |
| `tests/test_sources.py`, `tests/fixtures/sources/` | 36 offline tests on saved real responses (see the README in the fixtures folder) |

How to run:
```
PYTHONIOENCODING=utf-8 python -m unittest tests.test_sources -v
PYTHONIOENCODING=utf-8 python -m mesa.sources cutshort wellfound --cap 5 --details 5     # rationed live look, own budget file
```

## How every adapter behaves
- Before every page load: `ctx.spend(site, kind, 1, logged_in)` then `ctx.pace(site, logged_in)`. Kinds used: `pages` (wellfound, cutshort, ycombinator, company_board, naukri, iimjobs, instahyre searches), `searches` / `job_views` / `company_views` (linkedin), `job_views` (iimjobs, instahyre job pages).
- `spend` says no -> the board stops with `partial` and keeps what it has. A rotation cursor in `cache/sources_state.json` makes the next run start where this one stopped.
- Login wall, captcha, checkpoint, "unusual activity", "Access Denied", HTTP 429 / 403 / 401 / 999 -> `blocked`, nothing retried. The block is remembered on the `ctx`, so `fetch_details` in the same run does not go back to that board (it answers `blocked`, "not attempted").
- Any other exception -> `error` with the message. `ctx.live == False` -> `error` ("Offline"), no network.
- No stealth plugin, no user-agent override in the browser, no cookie / password / code handling anywhere (a test greps the code for it).
- Extra keys on a job beyond `RAW_FIELDS` (harmless, optional): `job_type` (wellfound, ycombinator, cutshort, linkedin after details), `seniority` and `closed` (linkedin job page: "No longer accepting applications"), `title_as_posted` (iimjobs).

## Live smoke run, one per board (cap: 5 search pages and 5 job pages per board)
| Board | Status | Reason | Jobs | With post date | Full JD from the listing | With `ctc_text` | 3 sample titles |
|---|---|---|---|---|---|---|---|
| wellfound | partial | 5-page test cap | 35 | 100% (exact) | 0% (job pages: 5 of 5 read, full JD) | 66% | Chief of Staff (Cube); Chief of Staff (People & Hiring) (Bhavana Group); Chief of Staff – Customer Operations (Nosh Robotics) |
| iimjobs | partial | 5-page test cap | 70 | 100% (exact) | 0% (job pages: 5 of 5 read, full JD) | 21% | Founder's Office Role - Startup (Orangemint Technologies); CG-VAK - Strategy & Founder's Office Associate - IIT (CG-VAK Software & Exports); Founder's Office Role - GTM Engineering |
| linkedin | blocked | HTTP 429 on the 3rd search | 120 (from 2 searches) | 100% (exact) | 0% (job pages not read: blocked) | 0% | Chief of Staff - Business Operations (Kwan Ventures); Chief of Staff (FRND); Chief of Staff (TAAS Partners) |
| instahyre | partial | 5 job-view test cap | 6 (see note) | 83% (5 exact, 1 unread) | 83% (read inside fetch) | 0% | Founder's Office (Comify); Founder's Office (Assurekit); Founder's Office (Arrowhead) |
| cutshort | partial | 5-page test cap | 229 | 100% (exact) | 100% | 91% | Product Intern (ELIVAAS); Product Operations Domain Lead (VY SYSTEMS PRIVATE LIMITED); ERP IT Support |
| naukri | blocked | "Access Denied" on the first page | 0 | - | - | - | - |
| ycombinator | partial | 5-page test cap | 81 | 100% (relative) | 0% (job pages: 5 of 5 read, full JD) | 60% | Content Marketer (SigNoz); Senior SDR (SigNoz); Product Manager, Communications (FirstWork) |
| company_board | partial | 5-board test cap (139 boards known) | 4 | 100% (exact) | 100% | 0% | Prior Authorization SME/Program Owner - US Healthcare (100ms); Analytics Engineer II (6sense); Full-Stack Engineer III (6sense) |

Every `partial` above is the test cap, not a board limit. Notes on the table:
- **instahyre**: the smoke run returned 6 of the 20 cards because the budget stop came before the other cards were stored. Fixed afterwards (all cards are stored first; covered by a test) but not re-run live, to stay inside the ration.
- **linkedin**: the first details attempt after the block also got a 429 (one page). The "blocked boards are not visited again in this run" guard was added because of it.
- company_board: of 413 jobs on those 5 boards, 342 were outside India and 67 older than 7 days (counted in `stats`).

## Facts re-tested today (logged-out)
- **LinkedIn**: the public search renders in headless Edge and **accepts the spec's boolean strings as they are** (Generalist and Product each returned 60 cards for India, past week; 8,000+ results for Generalist). Cards carry a real date (`<time datetime="2026-12-17">`), so precision is `exact`. One job page and one company page opened without a wall in the morning (description 2,864 characters, "Over 200 applicants", company size / type / industry). After 5 searches + 2 pages in about an hour from this IP (other agents also used LinkedIn), the search answered **HTTP 429**. Logged-out search has a low ceiling on a shared IP; `max_searches_per_run: 60` logged-out in rules.json looks far too high. I saw no "Reposted" text on a logged-out page; `is_repost` is set only when that word appears and stays `None` otherwise.
- **Naukri**: "Access Denied" (Akamai) to headless Edge on the first page, 3 of 3 attempts (2 URL styles, then v1's exact URL style). Headless Edge sends `HeadlessChrome` in its user-agent; v1 worked only because it overrode the user-agent. That is detection evasion, so this build does not do it. Result: Naukri is `blocked` today, and nothing in `naukri.py` beyond the block check could be verified live (parser tested on a synthetic body only).
- **IIMJobs**: v1's "No Job Found" is true only for the old `/k/<kw>-jobs` address. **`/search/<kw>-jobs` lists 50 jobs a page without sign-in**, with exact creation time, locations, experience, application count and, on 21% of cards, salary. The page's "Posting > Last Week" control works logged-out (20 and 27 cards, all dated 13-19 Dec). Job pages open logged-out with the full JD. So IIMJobs does not need sign-in for sourcing, contrary to `rules.boards.iimjobs.login = "required"`.
- **Instahyre**: cards have no date and no pay logged-out (confirmed). But **each public job page states `datePosted`** (e.g. 2026-12-07) and the full JD in its schema.org block. The adapter therefore opens the job page for cards whose title contains a Mesa role title, inside `fetch()`, within the job-view budget, and remembers the answer in `cache/instahyre_pages.json`. Title search with all allowed cities in one request works ("Founder's Office": 169 results, all in Bangalore / Mumbai / Delhi / Gurgaon / Hyderabad). No sign-in needed; no pay shown anywhere logged-out. The single-job JSON endpoint answers 404 logged-out.
- **Cutshort**: plain HTTP works (confirmed), 50 jobs a page, newest first. The listing carries the whole JD (compared with one job page), so `fetch_details` is a no-op. Pay shown as "Best in industry" is stored as not listed (`ctc_text = ''`).
- **Wellfound**: plain HTTP works. Unknown role slugs return a generic engineering list with HTTP 200; **v1's `founders-office` and `strategy` slugs were such pages** (also `business-operations`). They are now detected (no `SeoRoleKeyword` record), discarded and remembered. Job pages give the full JD.
- **Y Combinator**: plain HTTP works. `/jobs/role/<role>/india` returns the same 31 jobs whatever the role, so the adapter stops asking for more role pages of a location once a page repeats. Dates are text only ("3 days", "about 1 year") -> `relative`.
- **Greenhouse / Lever / Ashby**: public JSON works; full JD and exact publish time in the listing.

## Searches (all terms from rules.json)
- LinkedIn and Naukri: the 4 boolean strings verbatim, plus a 5th string built from the spec titles the 4 do not contain ("Office of the CEO", "CoS", "EIR", "Business Strategy", "City Manager", "RevOps", "APM", "Sales Manager" ...), so all 10 roles are searched. LinkedIn: 5 strings x (India with the remote filter + 7 city names) = 40 searches, `f_TPR=r604800`, `sortBy=DD`. Naukri: 5 strings x (5 city groups + remote), `jobAge=7`; falls back to one search per quoted title when a boolean search returns nothing, and records which style worked in `stats.notes` (untested, see above).
- IIMJobs and Instahyre have no boolean search: one search per title (36 titles after removing duplicates and titles contained in another title).
- Wellfound, Cutshort, YC: the board's own role pages x India + allowed cities. Role-page names are board vocabulary kept in each adapter.
- Chennai, Kolkata and Ahmedabad are never searched (tested over every URL builder). India-wide pages do return jobs there; the location check drops them.

## Deviations from the contract
1. `iimjobs` and `instahyre` never return `needs_login`: both work logged-out, so the status would be false. The reason text `Sign-in needed: run  python -m mesa.login <site>` and the `needs_login` status exist (`common.NeedsLogin`) and are tested, but no adapter raises it today.
2. Instahyre reads job pages inside `fetch()` (only for cards whose title contains a role title), because the post date exists nowhere else and the age check runs before `fetch_details`.
3. `company_board` leaves out jobs outside India and older than `post_age.max_days` before returning (counted in `stats`), otherwise every run would return thousands of global jobs with full JDs. "Remote" without a country is kept for the location check to judge.
4. IIMJobs titles are posted as "Company - Role - detail". `title` drops the company prefix only when the board's own designation field confirms where the role starts; the untouched text is in `title_as_posted`.
5. LinkedIn `fetch_details` also reads the company page (company-view budget) and stores it in `cache/li_company.json` in v1's record shape, so enrichment does not look the company up again.
6. `session.open` reports `logged_in` from a yes/no marker file that `mesa.login` writes into the profile folder (`mesa_signed_in.json`), not by inspecting cookies.

## Untested (no profile exists, or the board refused)
| What | Why | How to verify |
|---|---|---|
| `python -m mesa.login <site>` with a real window | I must not create a profile or sign in. Tested with a fake window only. | Run it for `linkedin`, sign in, close the window: it must print `signed in: yes` and `profiles/linkedin/mesa_signed_in.json` must say true. The signed-in address patterns in `session.SITES` are verified for none of the sites (LinkedIn's `/feed` is the only one I am confident of); if it prints `no` after a real sign-in, the pattern for that site needs fixing. |
| `session.open` with a profile folder (persistent Edge context) | same | `python -m mesa.sources linkedin --cap 2` after sign-in: `stats.logged_in` must be true. |
| LinkedIn signed-in search and job pages | The signed-in layout uses different markup. `parse_search` reads the logged-out markup only; with a profile it stops with `error: signed-in LinkedIn search layout is not supported yet`. | After sign-in, save one search page and one job page with `MESA_SOURCES_DUMP=<folder>` and extend `parse_search` / `DETAIL_JS`. Until then LinkedIn is better left logged-out (delete `profiles/linkedin/`). |
| LinkedIn "Reposted" on a real page, the `f_WT=2` remote filter, salary on a job page | Not seen logged-out. The repost logic is tested with a hand-made input. | Signed-in pages show "Reposted N days ago"; check `is_repost` on such a job. |
| LinkedIn job + company pages through the adapter itself | Read once by a probe script; the adapter run hit the 429 first. Fixtures were made by running the adapter's page scripts on those two saved pages. | `python -m mesa.sources linkedin --cap 2 --details 2` on a day LinkedIn is not rate-limiting. |
| LinkedIn wall page | No real wall page was served, only HTTP 429. Wall detection is v1's rule (authwall / checkpoint / sign-up title / home redirect), tested with fakes. | - |
| Naukri: everything after the block check | Access Denied. | Needs an owner decision first (question 1). Then `python -m mesa.sources naukri --cap 3 --details 2` with `MESA_SOURCES_DUMP` set, and replace the synthetic fixture. Unverified: the boolean string in `k=`, the `wfhType=2` remote parameter, the salary-band pass that sets `ctc_hidden_band`, whether `createdDate` is the first posting or a refresh, the job-page description block. |
| Wellfound / Cutshort role slugs not yet requested | Only the first 5 pages ran. Unknown slugs cost one page each, then are skipped for good. | Watch `stats.notes` of the first full run. Known good: Wellfound `chief-of-staff`, `program-manager`, `product-manager`, `growth-manager`; Cutshort `product-manager`, `business-operations`, `operations`, `product-strategy`, `startup`. Known missing: Wellfound `founders-office`, `strategy`, `business-operations`, `entrepreneur-in-residence`, `key-account-manager`; Cutshort `chief-of-staff`, `program-manager`, `strategy`. |
| Cutshort work mode other than On-site | Only `remote_not_okay` was seen; `remote_only` / `hybrid` are guesses. | Look for a remote job in a dump. |
| A full-budget run of any board | Ration. | First scheduled run. |

## Known gaps
- **Budget is per day, not per run.** `Ctx.spend` keeps one file per day, so a cap named `max_pages_per_run` is used up by the first run of the day and the three later runs return `partial` at once. The rotation cursor softens it, but the integrator should decide (question 2).
- IIMJobs costs two page loads per title (the plain page, then the "Last Week" filter). With 30 pages a run that is 15 of 36 titles per run.
- Instahyre shows 20 cards per title in the board's own order (no newest sort logged-out); only the first page is read.
- Cutshort's JSON holds a numeric salary range even when the employer shows "Best in industry". It is not used: the employer chose not to list it.
- `open_roles` is not sent by any adapter (no board states it on the pages read).
- Wellfound role pages have no newest-first option; old posts come back and are dropped by the age check.
- YC city pages other than `india` and `bengaluru` were not requested.
- Live traffic used today across probes and the smoke run was more than one test run per board: LinkedIn 5 searches + 1 job + 1 company page (+1 refused); Naukri 3 pages (all refused); IIMJobs 11 search loads + 6 job pages over 5 short runs; Instahyre 4 search calls + 6 job pages; Wellfound 10 listings + 6 job pages; Cutshort 10 listings + 1 job page; YC 6 listings + 6 job pages; company boards 8. Each single run stayed within 5 + 5.

## Answers to other agents
- **A** ("signed-in board formats not seen"): IIMJobs gives `ctc_text` like `20-35 LPA` (or `''`), `experience_text` like `1 - 4 yrs`, `locations_raw` like `["Bangalore"]`, `["Gujarat", "Ahmedabad"]`. Instahyre gives no pay, `experience_text` like `4 years` (after the job page), `locations_raw` like `["Bangalore", "Chennai"]`. Wellfound: `₹3L – ₹12L • No equity`, `3 years of exp`, sub-localities such as `HSR Layout`, and `Remote (India)` / `Remote` as an extra location when the job is remote. YC: `₹1.5M - ₹3M INR`, `$15K - $30K`, locations `["India", "Remote (US)"]`. Cutshort: `₹6L - ₹20L / yr`, `Bengaluru (Bangalore)`. Ashby boards: `$190.1K – $273.2K • Multiple Ranges` (Lever pay is assembled as `<currency> <min>-<max> per <interval>`; none seen live).
- **C** (item 8, `description_complete`): it is True only for Cutshort (listing text equals the job page), Greenhouse / Lever / Ashby (the API's full content), and after a job page was read (LinkedIn: the whole description element; Wellfound, Instahyre, IIMJobs: the page's schema.org description; YC: the page's own job JSON). Naukri's card text is a snippet and stays False.
- **C** (hints): `linkedin_url` is now sent by cutshort, ycombinator (after details) and linkedin. `confidential` comes from IIMJobs. `open_roles` is not available. Your LinkedIn records in `cache/li_company.json` (`v: 3`) are read by `linkedin.fetch_details` before spending a company view.
- **D** (closed jobs that answer 200): LinkedIn keeps the page and shows "No longer accepting applications" (the adapter sets `closed: True` on the job when it reads the page). Wellfound and Instahyre answered 404 for nothing today, so their closed-job behaviour is unknown. LinkedIn will often answer D's plain GET with 429 / 999.
- **E**: `python -m mesa.login <board>` exists for linkedin, naukri, iimjobs, instahyre, wellfound, cutshort. No adapter returns `needs_login` today.

## Questions
1. **Owner / integrator - Naukri.** It refuses honest headless Edge. Options: (a) leave it `blocked`; (b) run it in a visible Edge window (`naukri.HEADLESS = False`; not tried, I did not want to work around a refusal without a decision); (c) sign in with `mesa.login naukri` and see whether the profile is served. v1's user-agent override is not on the list.
2. **Integrator - budget period.** Should `max_*_per_run` reset per run? Today it is one counter per day.
3. **Integrator - rules.json.** `boards.iimjobs.login` and `boards.instahyre.login` say "required"; both work logged-out. LinkedIn logged-out `max_searches_per_run: 60` should probably be 5-10 on this IP.
4. **Integrator - LinkedIn JD reads.** After a 429 on search, job pages are refused too, so on a bad day LinkedIn jobs arrive with no JD (education `unknown`). Running LinkedIn `fetch_details` for survivors of earlier runs first, before new searches, would use the quiet period better.
5. **A** - IIMJobs `title` drops the company prefix (deviation 4). Say if you would rather match on `title_as_posted`.
