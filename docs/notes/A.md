# Agent A notes: rules engine (`mesa/rules.py`)

## What was built
- `mesa/rules.py`: `match_title`, `level_of`, `parse_years`, `parse_ctc`, `locate`, `work_mode_from_text`, `norm_company`, `dedupe_key`,
  `apply_cheap_checks`, `recheck_with_jd`, `check_duplicate`, `finalize`. Also exposed (additive): `age_check(job, today, rules)`,
  `ctc_check(ctc, rules) -> (status, detail)`, `find_ctc_in_text(text, strict=True)`, `business_analyst_check(jd, rules) -> (status, detail)`,
  the note constants `NOTE_CTC`, `NOTE_RELATIVE`, `NOTE_REPOST_UNKNOWN`, and `report()`.
- `tests/test_rules.py`: 55 tests (stdlib unittest, offline, `Ctx(live=False)` with the sourcing day pinned to 2026-12-19).

Run:
```
PYTHONIOENCODING=utf-8 python -m unittest tests.test_rules -v      # last run: Ran 55 tests, OK
PYTHONIOENCODING=utf-8 python -m mesa.rules report [sample] [seed]  # sanity report over the v1 titles in cache/
```

## Golden cases
Every case in `titles`, `title_review`, `business_analyst`, `locations`, `ctc`, `age` and `dedupe` of `tests/cases.json` passes
(`role_any`, `status_any` and `why` alternatives such as `no_match_or_exclude` are honoured). No golden case was left unsatisfied and I
do not think any of them is wrong. v1's `benchmark.PAY_GOLDEN` is asserted unchanged as well.

## How the pieces behave
**Title (check 1).** A title is lower-cased and split into words; apostrophes and in-word hyphens vanish (`Founder's Office` = `Founders Office`,
`Chief-of-Staff` = `Chief of Staff`), `&` reads as `and`, `/` is a space, `V.P.` reads as `vp`. A dash with a space beside it, a comma, a colon
or a bracket is a *break*: a phrase never matches across a break. Order: exclude terms (with `exclude_title_exceptions`), then
`seniority.above_range_terms` (with `above_range_exceptions`), then the role phrases (`titles` + `extra_titles` when `use_extra_titles`), longest
phrase first, then the lower row. `Head of` / `Head -` / `Head,` outside the matched phrase fails as `above_range` unless the role is in
`head_of_allowed_role_ids`. `seniority.review_terms` and `quality_guards` give `review` with the role still assigned.
`Business Analyst` (rules.business_analyst) matches only when no normal role matched and returns `review` with role `strategy` until the JD is read.

**Level.** Title terms from `rules.level`, then years asked, then the role's `default_level`. A title with both a junior and a senior term
("Senior Associate") is `Mid`.

**Age (check 2).** `age_days = ctx.today - posted_at`. No readable date fails. A repost fails when `original_posted_at` is older than the cap,
passes when it is inside it, and passes with the note "Repost: the original post date is not shown" when unknown.

**Location (check 3).** Aliases from `locations.allowed` map to canonical cities (whole words: Punjab is not Pune). Remote counts when the
string also says India or names no place at all; "Remote, United States" and `["Remote", "United States"]` fail. `["India"]` alone and `[]` are
`unknown`. Work mode: `work_mode_hint`, then the location strings, then explicit JD/title phrases.

**CTC (check 4).** Ported from v1 (`collector.parse_pay`, `linkedin.find_pay`, `linkedin.clean_pay`). Fails only when the top of the listed
range (or the single listed figure) is below `ctc.min_lpa`. Anything that is not clearly an annual salary is "Not listed".

**Duplicates (check 8).** `dedupe_key` = normalised company + `|` + normalised title. A job that already has a failed check is left alone and
does not claim its key.

**Verdict.** As in the contract. Notes written by `finalize`: `Needs review: <detail>`, the detail of every `unknown` check,
`Not checked yet: <check ids>`, `CTC not listed`, the repost note, and the relative-date note. Notes written by other agents are kept, in front.

## Deviations from the contract / additions (all additive)
1. `locate(..., work_mode_hint=None)`: one extra optional argument for the board's structured work-mode field.
2. `apply_cheap_checks` also sets `years_min` (from `experience_text`), and fills `locations`, `work_mode`, `age_days` and `ctc` even when an
   earlier check failed, so the Rejected view can show them. Only the recorded *checks* stop at the first fail.
3. `recheck_with_jd` also turns a location that was `unknown` because it said only "India" into a pass as Remote when the JD (or the board's hint)
   explicitly says the role is remote. An empty location list is never upgraded.
4. `recheck_with_jd` does nothing on a job that already failed a cheap check.
5. Level is `None` when no role matched (the contract lists only Junior/Mid/Senior).

## For the integrator
Things I could not settle from `rules.json`; I implemented the most defensible reading and did not edit your files.

1. **Missing checks at `finalize`.** The contract's verdict rule only speaks of checks that ran. A job with no fail and no review is `qualified`
   even if education / company / agency / duplicate never ran; `finalize` then adds the note `Not checked yet: education, company, agency, duplicate`.
   Agent D only filters on `verdict == "qualified"`, so **the pipeline must run all eight checks before `finalize`**, or tell me to return `review`
   for jobs with missing checks instead.
2. **"Revenue Operations Manager" and "Rev Ops Manager" land in row 6 (Operations Manager), not row 7 (Revenue).** "Revenue Operations" and
   "Operations Manager" are the same length, so the lower row wins, exactly as the contract says. Both still pass. Fix in rules.json: add
   `"Revenue Operations Manager"` and `"Rev Ops Manager"` to the Revenue role's `extra_titles`. (`test_known_tie_is_documented` pins today's behaviour; update it when you change the rule.)
3. **`Key Account Manager - Star Accounts (West)` is excluded** by the bare word "Accounts", because only the phrases in
   `exclude_title_exceptions.Accounts` shield it. Seen once in the real titles. Possible fix: add "Star Accounts" style phrases, or tell me to
   skip the "Accounts" exclude whenever a row-10 phrase matched.
4. **Real titles that do not match because the phrase is not in rules.json** (false negatives worth a look; add to `extra_titles` if wanted):
   "Senior Manager - Marketing" / "Manager - Marketing", "Manager/Sr Manager - Product Marketing", "Manager Operations" (no dash),
   "Manager Business Development" (no dash), "Business Development Lead", "Business Development Head", "General Manager - Business Development",
   "Strategic Account Manager" / "Strategic Accounts Manager", "Enterprise Account Manager", "National Account Manager", "Partnership and Alliance Lead",
   "Product Operations Lead", "Senior Manager - Program Management", "Marketing Head", "Head - Growth".
5. **"Sales Manager" is the noisiest phrase**: 184 of the 511 matched real titles are row 10, many of them traditional field sales
   ("Area Sales Manager", "sales manager - building material", "Regional sales manager (Shuttering Plyboard)"). The company and CTC checks
   will remove most; if not, a `quality_guards` entry for row 10 would.
6. **Loose spec phrases that pass as written**: "Business Operations Executive" and "Executive Assistant To CEO - Business Operations & Sales"
   (spec phrase "Business Operations"; the second also relies on the `to CEO` exception), "PMO in CEO Office with an International BPO"
   (`CEO Office`), "Operations Manager for NGO", "Teacher Ops Manager - Campus", "Securities Operations Manager" (no frontline term hits).
7. **`Head` rule.** The rules hold no list of "head" wordings, so the three forms from the task text (`Head of`, `Head -`, `Head,`) are the only
   structural test in the code. "Head Operations", "Business Development Head", "Marketing Head (D2C)" match no phrase and are `no_match`.
   "Sales Manager - Head Office" passes on purpose.
8. **Level terms inside other phrases.** "Lead" in "Marketing Manager - Lead Generation" and "Group" in "Aditya Birla Group - Brand Manager"
   read as Senior. No guard list exists in rules.json.
9. **CTC edge behaviour not covered by rules.json** (parsing vocabulary, kept in code):
   - figures below 1 LPA are not an annual salary (v1 rule): `₹1000-1500`, `₹20 - ₹25 / mo` (a Cutshort artefact) are "Not listed";
   - `₹0L - ₹50L` reads as "up to 50"; `Upto 10 Lacs` has `min_lpa` None; `25L+` has `max_lpa` None and passes (the top is open);
   - there is no upper sanity bound: Cutshort's `₹10000L - ₹30000L` is kept "as listed" and passes;
   - per-month figures are multiplied by 12; EUR / GBP / AED / SGD are "Not listed" (only `usd_inr` exists in the rules);
   - a figure found inside a JD counts only when a pay word (CTC, salary, compensation, package, LPA, per annum, stipend) is in the same
     sentence and no budget / portfolio / target / funding word is. This is stricter than v1's `find_pay`, because a false hit rejects a good job.
     A split such as "12 LPA fixed + 10 LPA variable" is still read as 12.
10. **Business Analyst with a mixed JD** (strategy words and SQL/reporting words both present) or a JD with neither goes to `review`; only a
    clean strategy JD passes and only a clean SQL/reporting JD fails. A trailing "s" is accepted on the JD terms ("founders", "dashboards").
11. **Plural tolerance.** Exclude terms, frontline terms and role phrases also match with a trailing "s" on the last word ("Interns",
    "Developers", "Program Managers"). Not stated in the contract.
12. **Post dates.** A date one day in the future is treated as today (time zone); further in the future fails as unreadable. An
    `original_posted_at` older than `posted_at` is treated as a repost even when `is_repost` is not set.
13. **Duplicate check order.** A job in `review` claims its key like any other, so a later `qualified` copy from another board is rejected as
    a duplicate. If that matters, feed `check_duplicate` the qualified candidates first.
14. **Dedupe normalisation choices**: a trailing legal word or "India" is dropped from the company ("Uber India" = "Uber"), a tagline after
    " - " / " | " / ": " and anything in brackets is dropped, `Sr`/`Jr` read as Senior/Junior in titles. A city suffix in a title
    ("Product Manager - Pune" vs "Product Manager") is **not** merged. A job with no company name gets duplicate status `unknown`.
15. **Unknown-check notes.** `finalize` copies the detail of every `unknown` check into `notes`. If agent C also appends its own note for the
    same thing ("Headcount not verified"), the row will carry both wordings.

## Sanity report on the real v1 titles
Source: `cache/jobs.json`, `cache/naukri_raw.json`, `cache/cutshort_raw.json` (titles de-duplicated case-insensitively).
Output of `python -m mesa.rules report 40 7`:

```
2326 distinct titles in cache/jobs.json + naukri_raw.json + cutshort_raw.json

Matched per role:
   1. Founder's Office              26   (of which review: 0)
   2. Chief of Staff                 3   (of which review: 0)
   3. Entrepreneur in Residence      2   (of which review: 0)
   4. Strategy                      30   (of which review: 10)
   5. Program Manager               34   (of which review: 3)
   6. Operations Manager            27   (of which review: 1)
   7. Revenue                        1   (of which review: 0)
   8. Product Manager              116   (of which review: 3)
   9. Growth and Marketing          88   (of which review: 0)
  10. BD and Partnerships          184   (of which review: 0)
  matched in total: 511

Not matched: no_match 1302, exclude 426, above_range 87

40 random matched titles:
  - Key Account Manager (Sales & Growth)  ->  BD and Partnerships
  - Field Marketing Manager  ->  Growth and Marketing
  - Growth Manager – Web Campaigns (Fintech)  ->  Growth and Marketing
  - Sr Performance Marketing Manager  ->  Growth and Marketing
  - Senior Product Manager Agritech company only  ->  Product Manager
  - Business Development Manager - Trusity  ->  BD and Partnerships
  - Founder's Office- Sales & GTM  ->  Founder's Office
  - Exp IT Sales Manager  ->  BD and Partnerships
  - Sr. Manager Corporate Strategy  ->  Strategy
  - Program Manager - Founder's Office  ->  Founder's Office
  - Business Development Manager (IT Sales-AMC/FMS)  ->  BD and Partnerships
  - Legal Business operations Associate Manager  ->  Operations Manager
  - Founder Office - Analyst  ->  Founder's Office
  - Product Operations Associate (Founder’s Office)  ->  Founder's Office
  - Enterprise Sales Manager_ERP Sales, AI,North America, AI, IT  ->  BD and Partnerships
  - Brand & Marketing Manager- Immediate joiners preferred  ->  Growth and Marketing
  - Product Manager (B2B)  ->  Product Manager
  - Growth Manager  ->  Growth and Marketing
  - Category Head (Sr. Marketing Manager) | Home Care Category  ->  Growth and Marketing
  - Jr. Marketing Manager  ->  Growth and Marketing
  - Associate, Founder's Office  ->  Founder's Office
  - CEO Office Manager | Governance & Strategic PMO  ->  Founder's Office
  - Product Manager - UPI  ->  Product Manager
  - Sr Principal Program Manager  ->  Program Manager [REVIEW]
  - ORRA Jewellery-Hiring Brand Manager-Mumbai-Luxury Retail Exp is must  ->  Growth and Marketing
  - Digital Performance Marketing Manager  ->  Growth and Marketing
  - Marketing Lead  ->  Growth and Marketing
  - Principal Consultant | Program Manager SPOC  ->  Program Manager [REVIEW]
  - Channel sales & partnerships manager  ->  BD and Partnerships
  - Founder s Office - Program Manager (Strategic / Vertical Owner)  ->  Program Manager
  - Senior Product Manager (Forward Deployed, Product company)  ->  Product Manager
  - Product Manager 2 (GenAI)  ->  Product Manager
  - Founder's Office  ->  Founder's Office
  - Program Manager, Operations  ->  Program Manager
  - Business Analyst - Calypso  ->  Strategy [REVIEW]
  - Digital Marketing Manager  ->  Growth and Marketing
  - Business Development Manager in Mumbai  ->  BD and Partnerships
  - Founders Office Associate  ->  Founder's Office
  - Founders Office - Profitable Unicorn Startup  ->  Founder's Office
  - Lead Product Manager  ->  Product Manager

40 random unmatched titles:
  - B2B Growth & Digital Marketing Executive  ->  no_match
  - PMO (EPC) / Project Manager  ->  no_match
  - Manager, Influencer Marketing  ->  no_match
  - CFO&EV -ERP Platforms-CL7  ->  above_range (CFO)
  - BDM - Sales  ->  no_match
  - Assistant Manager ( Tax )  ->  no_match
  - Revenue Executive  ->  no_match
  - General Manager ( Sales & Marketing)  ->  no_match
  - Digital Support Executive  ->  no_match
  - Principal Software Development Engineer  ->  exclude (Engineer)
  - Manager- Marketing & Communication  ->  no_match
  - Application Production support  ->  no_match
  - Marketing Assistant  ->  no_match
  - ASM  ->  no_match
  - Manager/Sr. Manager - Sales Strategy (Growth & Transformation)  ->  no_match
  - Customer Support Executive / Manager  ->  exclude (Customer Support)
  - CRM Marketing Executive  ->  no_match
  - Account Manager (Enterprise Accounts)  ->  no_match
  - AI-Native Sales & Business Development Executive  ->  no_match
  - Senior Data Engineer  ->  exclude (Engineer)
  - Client Servicing  ->  no_match
  - Director HR  ->  exclude (HR)
  - Tax Services Manager – Partnerships  ->  no_match
  - Paid Media Strategist  ->  no_match
  - Manager - Corporate Investigations  ->  no_match
  - Sr.Finance Executive  ->  exclude (Finance)
  - Infra Solution Specialist - Data Center  ->  no_match
  - Visa Consultant  ->  no_match
  - Project Head-Marketing  ->  no_match
  - SEO Executive & Digital Marketing Specialist  ->  no_match
  - Regional Manager - US Region  ->  no_match
  - Branch Manager – Training Institute  ->  no_match
  - Sr Analyst - Supply Planning  ->  no_match
  - Senior Manager- Commercial Sales (Americas)  ->  no_match
  - Operations Executive  ->  no_match
  - Corporate Sales Closer  ->  no_match
  - Business Development Rep -US/Canada Market -Inbound /Outbound  ->  no_match
  - Manager - Business Consulting PI - FS - CNS - BC  ->  no_match
  - Manager, GBS - Global Project Management  ->  no_match
  - Resident Engineer L3 Fortinet  ->  exclude (Engineer)
```

What I fixed after reading these lists: `City Head - Hyderabad` was wrongly failing the `Head -` rule (the word is part of a listed title);
`Sr.Finance Executive` was read as one word `srfinance` and escaped the Finance exclude; `Hiring ... Program Managers` (plural) did not match;
`₹0L - ₹50L` was read as a flat 50; `5 - 100 years` gave no years.

Remaining doubts from the lists are items 2 to 8 above. In the matched sample the ones a human may not want are
"Legal Business operations Associate Manager", "CEO Office Manager | Governance & Strategic PMO", "Category Head (Sr. Marketing Manager)" and
"Founders Office - Profitable Unicorn Startup" (v1 dropped this one as a recruiter-style title; here that is the agency check's job).

## Answers to other agents
- D (docs/notes/D.md) has no question for A. Confirming what D relies on: `dedupe_key` is `<company>|<title>` and the company part never
  contains `|`; `NOTE_RELATIVE` contains the word "approximate"; a missing post date always fails the age check.
- No other notes files existed when I finished (B, C, E).

## Untested / known gaps
- Nothing here was run against live boards (rule 6: no network for A). The salary, location and experience parsers were run over the real
  strings in the three cache files above (598 distinct CTC strings, 679 distinct location lists) and eyeballed, not exhaustively verified.
- `recheck_with_jd` was tested with hand-written JDs only, not with real fetched descriptions.
- Signed-in board formats (IIMJobs, Instahyre salary and location strings) have not been seen yet.
