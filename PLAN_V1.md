# Mesa startup-job sourcing: plan from the MoM

Owner: Amanda · V1 due **Fri 18 Dec 2026 (EOD)** · Review **Mon 21 Dec 2026**
Goal: a repeatable way to source **≥20 live, published startup jobs** that fit Mesa candidates, in a spreadsheet. POC identification comes after the first pass.

## 1. What the MoM asks for, mapped to what the API can do

Checked against the Fantastic.jobs docs and live probes using the free `active-jb-count` endpoint.

| MoM rule | How we apply it | Status |
|---|---|---|
| Posted in last 0–7 days, newer preferred | `time_frame=7d`, sort by `date_posted` desc, show age. LinkedIn has a reliable `date_posted`. Wellfound/YC `date_posted` is the original listing date, so use `date_created` ("found on") for those | OK, but see caveat on Wellfound/YC below |
| Capture reposts | Not a native flag. Track `(company, normalised title)` across runs in a seen-table: same key with a new `id`/date = **repost**; flag it, don't drop it | Build |
| 7–10 day exception (CoS at 9 days) | A separate "Older – exception" tab fed by `time_frame=6m` + `date_posted` 7–10d, **off by default** | Optional |
| Role families (4) | Title keyword sets per family (§3), then an LLM check on title + description to assign the family and reject mismatches | Build |
| Exclude finance, design, engineering, HR, telecalling, internships | `ai_employment_type=FULL_TIME` (drops interns), `exclude_ai_taxonomies_a` (Engineering, Finance & Accounting, Human Resources, Art & Design, Customer Service), plus a title-exclusion regex | OK |
| RevOps | **Unresolved**, so don't auto-include or auto-exclude. Put it in a `needs_review` column | Ask |
| Founder-led, ≤1,000 employees | `organization_headcount_lt=1000` (LinkedIn headcount). Allowlist (Zomato, Blinkit) bypasses it. "Founder-led" has no API field, so it's a manual or LLM flag on the company | Partial |
| Tier-1 metros; avoid Indore, Chandigarh | `location=` Bengaluru/Bangalore, Mumbai, Hyderabad, Kolkata. Post-filter drops Indore/Chandigarh | OK, needs the city list confirmed |
| Company-posted, not agency | `organization_agency=exclude` (LinkedIn recruitment-agency flag), plus name-clue flag (consulting, staffing, placement, talent, HR solutions) as **flag, not auto-reject** | OK |
| Sheet columns: company, title, family, location, posted date, CTC if available, headcount, link | `organization`, `title`, derived family, `locations_normalized`, `date_posted`, `ai_salary_*` (blank if null), `org_linkedin_headcount`, `url` | All fields exist |
| Sources: LinkedIn, YC, Wellfound | Covered by `active-jb`. iMJobs, Instahyre, Naukri and TrueUp are **not** covered | See §5 |

## 2. Sizing: the filters need to be tighter than my demo

Free count queries (7-day window, full-time, agencies excluded, <1,000 employees, India):

| Filter set | Jobs, 7d |
|---|---|
| Broad role keywords, all India | 2,565 |
| Tier-1 cities only, **no** title filter | 6,187 |
| Generalist titles, Tier-1 | 96 |
| Product titles, Tier-1 | 68 |
| Growth/marketing titles, Tier-1 | 154 |
| BD/partnerships/sales titles, Tier-1 | 339 |
| **All four families, Tier-1** | **626** (24h window: 207) |

- The count endpoint costs 0 credits (my balance stayed at 145 across all of these calls). Use it to tune filters before fetching anything.
- The quoted plan is about **1,000 jobs per month**. A daily run at current filters would pull about 90–200 jobs a day, which is far over budget.
- BD is the biggest bucket, and "enterprise sales" and "business development" are broad. Decide whether those families need narrowing (for example, senior-only or founder-led companies only).
- Levers to cut volume: title exclusions (-intern -engineer -designer -HR), `ai_experience_level`, a headcount floor, an organisation allowlist, and limiting runs to 24h incrementals.
- Current key balance is **145 credits**. That's enough for about one tuned V1 pull of ≤140 jobs, which covers the "≥20 jobs" target. It is not enough for a full 7-day backfill at today's filters (626). Options are a top-up or a tighter query for V1.

## 3. Role-family keyword sets (starting point, to be confirmed with Amanda)

- **Generalist:** founder's office / founders associate, chief of staff, strategy, program(me) manager, operations manager, business operations. RevOps goes to review.
- **Product:** product manager, product lead, TPM / technical program manager, product owner. APM is deprioritised: flag it, don't auto-include.
- **Growth & marketing:** growth, brand, performance marketing, GTM strategist / GTM engineer.
- **BD & partnerships:** partnerships, key account management, enterprise sales, business development.
- **Exclude by title:** intern, telecaller/telecalling, HR / talent acquisition / recruiter, finance, accounts, UI/UX/designer, software/engineering/tech lead.

## 4. Workflow for V1 (what Amanda gets on Friday)

```
[Fantastic.jobs active-jb: 7d, 3 sources, server-side filters]
        -> title exclusions + Tier-1 city check (drop Indore/Chandigarh)
        -> classify role family (rules, then LLM check on title+description)
        -> dedupe: same company+title in many cities becomes one row; repost flag from seen-table
        -> flags: agency-name clue, founder-led?, RevOps, APM, hybrid-city
        -> Google Sheet tab "Jobs" (the 8 agreed columns + flags) + tab "Excluded" with reason
        -> manual review of ≥20 jobs -> POC identification (step 2, later)
```

The "Excluded" tab with a reason per row makes the filters easy to audit and tune.

## 5. Build vs buy (investigate, not decide)

| | Fantastic.jobs (what we have) | Custom scraping | Hybrid (recommended to investigate) |
|---|---|---|---|
| Upkeep | Provider maintains the integrations | LinkedIn/Wellfound/YC change and block; ongoing breakage | API for LinkedIn/YC/Wellfound; custom or manual only for gaps |
| Cost | About $25/month per 1,000 jobs; volume depends on filter tuning | Free, but engineer time; LinkedIn scraping carries ToS and account risk | API plus a small LLM cost for classification |
| Coverage | LinkedIn, Wellfound, YC | Anything | Naukri, Instahyre, iMJobs and TrueUp need a separate check |

For a team of about 5, the hybrid is probably cheapest overall: use the API for the three platforms, and use Anthropic API keys only for the classification step, which is where the cleanup effort goes. This is a recommendation to validate on Monday, not a final decision.

## 6. Timeline

| When | What | Output |
|---|---|---|
| **Thu 17 Dec (today)** | Confirm the open questions below with Amanda (short message) | Decisions on RevOps, cities, hybrid rule |
| **Fri 18 Dec** (a.m.) | Retune the existing tool: 7d window, FULL_TIME, agency exclusion, headcount cap, Tier-1 cities, title exclusions, family classifier, 8-column export | Tool producing the filtered list |
| **Fri 18 Dec** (p.m.) | Run once (≤140 credits), inspect, fix obvious misses; write the 1-page workflow | **V1: workflow doc + sheet with ≥20 reviewed jobs** |
| **Mon 21 Dec** | Walk through V1; decide build vs buy, run frequency, budget | Decisions |
| After Monday | Daily/twice-daily schedule (noon/6 PM); repost tracking; push to Google Sheets automatically | Automated feed |
| After that | Watch the ~500 already-contacted startups for new roles (`organization`/`organization_slug` filters, free count check first); evaluate Naukri, Instahyre, iMJobs, TrueUp; POC identification | Extensions |

## 7. Open questions for Amanda

1. **RevOps:** include, exclude, or review? Where is the line between RevOps and "revenue-specific" roles?
2. **Cities:** the MoM names only Bangalore, Mumbai, Kolkata and Hyderabad. Are Delhi-NCR/Gurgaon, Pune and Chennai in or out?
3. **Hybrid roles:** is a hybrid role acceptable only in Tier-1 cities, or anywhere? What about fully remote?
4. **Company size:** headcount < 1,000 from LinkedIn is a proxy. Is the founder-led check manual, or do we infer it?
5. **Age rule:** is the 7-day cut-off measured from the original post date or the latest repost date?
6. **Budget:** is about $25/month per 1,000 jobs acceptable? At current filters we'd likely need more, or tighter filters.
7. **Run schedule:** once a day or noon + 6 PM? (Twice daily doubles the repeated results unless we dedupe against previous runs.)

## 8. Risks

- **Credit burn:** broad filters exhaust the plan within days. The free count endpoint is the guard.
- **Wellfound/YC freshness:** these are small feeds with unreliable posted dates, so the "last 7 days" rule is approximate for them.
- **Classifier accuracy:** keyword matches will be noisy. The LLM check and the "Excluded" tab let you see what was dropped.
- **LinkedIn headcount:** can be missing or stale. Show it as blank rather than guessing.
- **Key exposure:** the API key was pasted in chat. Rotate it once V1 is demoed.
