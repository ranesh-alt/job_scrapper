# Agent C notes: enrichment (`mesa/enrich/`)

## What is built
| File | What it does |
|---|---|
| `mesa/enrich/__init__.py` | `run(jobs, ctx)`: sets `education`, `company_profile`, `agency` on every job and records the three checks in that order. Returns stats. |
| `mesa/enrich/education.py` | `assess(description, complete, rules) -> {outcome, label, evidence}`, plus `status(outcome, rules)` and `detail(result)`. |
| `mesa/enrich/company.py` | `profile(job, ctx)`, `assess(profile, rules) -> (status, detail, notes)`, `lookup(jobs, ctx)`; also `map_stage`, `band_for`, `parse_size`. |
| `mesa/enrich/agency.py` | `assess(job, profile, ctx, fetch=True)`, the four pre-website signals, `read_website`, `website_verdict` (cached homepage check). |
| `mesa/enrich/names.py` | Company-name handling: v1 cache key, whole-name list matching, the "is this page the same company" guard. |
| `mesa/enrich/pages.py` | `http_get` and the four pure page parsers (Wellfound, AmbitionBox, LinkedIn, Tracxn) + the Tracxn address search. |
| `mesa/enrich/report.py` | Offline sanity report over `cache/jobs.json` (the numbers below). |
| `tests/test_enrich.py` | 60 tests, offline. `tests/fixtures/enrich/` holds 7 trimmed real pages. |

Run:
```
PYTHONIOENCODING=utf-8 python -m unittest tests.test_enrich -v
PYTHONIOENCODING=utf-8 python -m mesa.enrich.report 30 7      # offline report over the real v1 companies
```

## Test result (real output, 19 Dec 2026)
`Ran 60 tests ... OK`. Every case in the `education` (14), `company` (29) and `agency` (9) sections of `tests/cases.json` passes; no golden case
was left unsatisfied and none looks wrong to me. Where a case allows two answers the code gives: "Manage the MBA hiring programme" -> `not_stated`;
"Hero Vired, 300" -> `pass`; "Acme Labs, Series A, no headcount" -> `unknown` with "Headcount not verified"; "Laksh Human Resource / Our client" -> `review`
(one signal, no website).

## How each check decides
**Education.** The JD is split into sentences. Terms come from `rules.education`. A master's mention is ignored when it is "master" the verb or
noun (Scrum Masters, master our product, master of spreadsheets), or about someone else (MBA admissions / hiring programme / courses being sold,
"founded by IIM alumni"). For a real mention: a preference word in its clause (preferred, a plus, good to have, desirable, not mandatory,
can apply) -> `masters_preferred`; joined to a bachelor's term by and / + / with -> `bachelors_and_masters`; joined by or / "/" -> `masters_preferred`
(either degree is accepted); otherwise `masters_required`. An explicit requirement anywhere beats a softer mention elsewhere. Partial JD and no
master's term -> `not_checked`, always. `bachelors_and_masters` shows the label "Master's/MBA required" (the sheet has five values).

**Company.** Order in `assess`: MNC / legacy list -> fail; scaled-startup list -> pass (any size, age or LinkedIn type); dropped company type -> fail;
legacy industry -> fail; over the cap -> fail; founded before the cut-off -> fail; headcount within the cap -> pass; else `unknown`.
Headcount source order: LinkedIn, Tracxn, AmbitionBox, Wellfound, then the board's own field. A LinkedIn record is used only through a page
address we were given (the job's `company_url`, a `linkedin_url` hint, the universe file, the company's own Wellfound page) or Mesa's name-verified
lookup; never by guessing the address from the name. Every other cache record must pass the name guard (exact normalised name, or a prefix of 6+ characters).

**Agency.** Signals: name term as a whole word; industry (exact, or one item of a comma list); JD phrase, the board's `confidential` flag, or a
complete JD that never names the company; `hiring_for_client`, or `open_roles` >= 15 across >= 4 cities or industries. Two or more -> fail with
no website visit. One -> homepage GET once per host (`cache/company_website.json`): sells hiring -> fail, sells something else -> pass with the note
"Agency doubt cleared: ...", not reachable / no website / offline -> review. A failed fetch is remembered for the day only and never as a verdict.

**Lookups.** `lookup` runs Wellfound -> AmbitionBox -> LinkedIn -> Tracxn. Every page goes through `ctx.spend` then `ctx.pace`. 401/403/407/429/999
stops that site for the run and records nothing; a network error records nothing; only a clean 404 / wrong-company page is stored as
`{"miss": true, "checked": day}`. New records are merged into the cache file (the file is re-read before writing). All four sites answered a
plain HTTP GET today, so no browser is used.

## Real companies, offline (`python -m mesa.enrich.report 30 7`)
```
companies: 249 (from 266 v1 jobs)
company check: pass 124, fail 2, unknown 123
headcount band found: 123 of 249 (49%)
  by source: {'Wellfound': 46, 'AmbitionBox': 35, 'LinkedIn': 26, 'Tracxn': 14, 'Y Combinator': 2}
funding stage found: 34 of 249 (13%)
  by stage: {'Series A': 11, 'Series B': 7, 'Seed': 7, 'Bootstrapped': 4, 'Series C': 2, 'Series D': 2, 'Pre-seed': 1}
  by source: {'Tracxn': 17, 'Wellfound': 13, 'Business Standard': 1, 'Inc42': 1, 'TechCrunch': 1, 'YourStory': 1}
  money raised known but no stage: 2
one-line description found: 70 of 249 (28%)
on Mesa list: 54 | scaled-startup list: 2 | MNC / legacy list: 1
fail reasons: {'over the headcount cap': 1, 'MNC / legacy list': 1}
v1 had a headcount of unknown origin that this profile could not source: 10
```
Reading these numbers:
- `cache/jobs.json` is v1's *kept* list, so few companies fail; that is expected, not a sign the fail paths are idle. The names-only check
  below runs the two lists against the 3,041 organisations v1 excluded.
- The counts include 8 lookups I added to `cache/` while developing (LinkedIn / AmbitionBox for Reo.Dev, Threatcop, Realatte, HashFame; Tracxn for
  SoulAce, Steps AI, Arth; Wellfound for Zixflow, which is not in this list). Before them the same report gave pass 119 / fail 2 / unknown 128,
  headcount 118 (47%), funding stage 31 (12%), description 66 (26%).
- v1's `headcount_n` mixed LinkedIn, AmbitionBox and paid-API numbers without saying which. The report passes it on as a hint only when the
  LinkedIn cache confirms it, so 10 companies that v1 showed a headcount for are `unknown` here (the API has no cache file to check against).
- Funding stage 13% and description 28% are low because only 31 Tracxn pages and 82 Wellfound pages are cached. 109 addresses in
  `cache/tracxn_urls.json` are still unread and 56 companies there have no address at all; a run may read 12 Tracxn pages (rules.pacing), so
  this climbs slowly. "Not found" is the honest value until then.

Names-only check over the 3,041 excluded organisations: 96 match the MNC / legacy list and 42 the scaled-startup list. I read every match whose
name is not exactly the entry (Adani Green Energy -> Adani, HDFC securities -> HDFC, Boston Consulting Group (BCG) -> BCG, InMobi Advertising ->
InMobi ...) and found no wrong one. Names that start with a listed name but were **not** matched, and so fall through to the headcount check:
Adani Global Capability Centre; Adani Ports and SEZ; Airtel International LLP-Airtel Africa; Hero Vired; JSW Sports Pvt Ltd; Jio Institute; Kotak Neo; Mahindra Holidays & Resorts India Limited; Mahindra University || Centre for Life Sciences; PwC Acceleration Center India; SBI Foundation; SalesForce-ad; Siemens Healthineers; TATA Marcopolo Motors Ltd. Dharwad; Vodafone Idea Limited; upGrad GSP. Of these Hero Vired, upGrad GSP, Jio Institute, Mahindra University, SBI Foundation and JSW Sports are arguably right to stay
unmatched; the rest are misses (see "For the integrator", item 2).

30 sample rows (seed 7):

| Company | Check | Detail | Band (source) | Funding (source) | Mesa list | One line |
|---|---|---|---|---|---|---|
| Osmos | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Brembo | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| LambTech | pass | 11-50 employees per Wellfound (cap is 1,000). | 11-50 (Wellfound) | Not found | - | We build the AI systems that make your competition wonder how you do i |
| Vitamed Healthcare | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Otavo.ai | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Mindcogs | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Pluckk | pass | 51-200 employees per Wellfound (cap is 1,000). | 51-200 (Wellfound) | Not found | yes | - |
| TAAS Partners | pass | 51-200 employees per Wellfound (cap is 1,000). | 51-200 (Wellfound) | Not found | - | - |
| Gryd Co. | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Threatcop | pass | 81 employees per LinkedIn (cap is 1,000). | 51-200 (LinkedIn) | Not found | - | AI-powered security awareness and email protection platform |
| Vistriqo | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| 30 Sundays | pass | 233 employees per LinkedIn (cap is 1,000); founded 2024. | 201-500 (LinkedIn) | Not found | yes | - |
| Bajaj Consumer Care | fail | Bajaj Consumer Care is on the MNC / legacy corporate list as Bajaj. | Not found | Not found | - | - |
| Caresmith India | pass | 11-50 employees per AmbitionBox (cap is 1,000); founded 2018. | 11-50 (AmbitionBox) | Not found | - | - |
| WrkTalk DigiSec AI Pvt Ltd | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Verona Matchmaking | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Corporate Steps | pass | 11-50 employees per AmbitionBox (cap is 1,000). | 11-50 (AmbitionBox) | Not found | - | - |
| Ace Blend | pass | 11-50 employees per AmbitionBox (cap is 1,000); founded 2018. | 11-50 (AmbitionBox) | Not found | yes | - |
| DRIP LABS | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| MARS Cosmetics | pass | 11-50 employees per Wellfound (cap is 1,000). | 11-50 (Wellfound) | Not found | - | A completely bootstrapped beauty products business offering high quali |
| Culinary Compass | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Freyr Energy Services Pvt Ltd | pass | 592 employees per LinkedIn (cap is 1,000); founded 2014. | 501-1,000 (LinkedIn) | Not found | - | - |
| Spyne | pass | 316 employees per LinkedIn (cap is 1,000); founded 2018. | 201-500 (LinkedIn) | Not found | yes | - |
| DaMENSCH | pass | 51-200 employees per Wellfound (cap is 1,000). | 51-200 (Wellfound) | Not found | yes | Premium Men's Essentials brand on a mission to empower the side less s |
| Aurassure | pass | 38 employees per Tracxn (cap is 1,000); founded 2022; Seed. | 11-50 (Tracxn) | Seed (Tracxn) | - | AI-powered climate intelligence and environmental monitoring solutions |
| IDfy - Baldor Technologies | pass | 501-1,000 employees per Wellfound (cap is 1,000). | 501-1,000 (Wellfound) | Not found | yes | AI-powered technology solutions to identify people and authenticate th |
| Syneos Health Commercial Solutions | pass | 501-1,000 employees per Wellfound (cap is 1,000). | 501-1,000 (Wellfound) | Not found | - | Biopharmaceutical commercialization and medical affairs solutions prov |
| Lifecraft4u | unknown | Headcount not verified: no employee count found on LinkedIn, Tracxn, AmbitionBox or Wellfound. | Not found | Not found | - | - |
| Xoxoday | pass | 349 employees per Tracxn (cap is 1,000); founded 2012; Series C. | 201-500 (Tracxn) | Series C (Inc42) | yes | A SaaS platform to align, engage, reward & recognize employees & chann |
| Finovista | pass | 35 employees per LinkedIn (cap is 1,000). | 11-50 (LinkedIn) | Not found | - | - |

Mistakes I can see in the sample and the wider list:
- **Syneos Health Commercial Solutions passes on "501-1,000 per Wellfound"**; the parent is a ~25,000-person MNC. Wellfound buckets are self-declared
  and understate large companies (v1 saw the same with InMobi and Meesho). `lookup` now confirms a Wellfound / AmbitionBox / board figure on
  LinkedIn when the page address is known, but offline the wrong pass stands. It is not on the MNC list.
- **Brembo, TÜV SÜD, IFF, Landis+Gyr, Linde, Wells Fargo** are MNCs that are not on `legacy_or_mnc`. They are `unknown` (or pass on a small Indian
  headcount), not fail.
- Social Beat (a digital marketing agency) and TAAS Partners pass: nothing in the rules drops marketing agencies or services firms.

## For the integrator
1. **Notes.** `mesa.rules.finalize` already copies the detail of `unknown` and `review` checks into the notes (A's note 15). To avoid two wordings,
   `run` adds only "On Mesa list" and "Agency doubt cleared: ...". The unknown company detail starts with "Headcount not verified". `company.assess`
   still returns `["Headcount not verified", "On Mesa list"]` as the contract asks.
2. **Name vocabulary lives in code** (`names.LEGAL_SUFFIXES`, `names.DESCRIPTORS`): the words that may follow a listed name without making it a
   different company (Bank, Services, Web, Consultancy, Labs, India, Green, Energy ...). It is what makes "HDFC Bank" HDFC but "Hero Vired" not Hero.
   If you want it in rules.json, add `company.name_suffixes` and `company.name_descriptors`; the code already reads them when present.
   Known misses with today's list (left to the headcount check): Vodafone Idea, Siemens Healthineers, Kotak Neo, Adani Ports and SEZ,
   PwC Acceleration Center, Mahindra Holidays, Tata Marcopolo Motors. Adding those as explicit `legacy_or_mnc` entries is the safe fix.
3. **Missing rule values, with the default I used.**
   - `agency.website_min_body_terms` (default 2): a hiring term in the title / description / headings means the site sells hiring; so do two or more
     different terms in the body. A single body mention ("beware of recruitment fraud") is "unclear" -> review. ABC Consultants' real homepage has no
     term in its headline but three in the body, which is why headline-only was not enough.
   - No rule says whether a Wellfound-only size counts as "verified". I treat every source as verification and name it in the detail.
   - Naukri's `ambitionbox_reviews` hint (v1: 300+ reviews ~ 1,000+ people) has no rule, so it is ignored.
   - v1's "raised >= $250M means large" cut has no rule, so it is not applied.
4. **Funding stages that map to nothing**: Angel, Debt, Grant, "Funding Raised", Acquired, Private Equity, and Wellfound's "Early / Growth Stage"
   badge -> stage stays empty ("Not found"); money raised is still recorded. "Pre-Series A" -> Seed, "Pre-Series B" -> Series A. Say if Angel
   should read as Pre-seed. "Unfunded" on Tracxn gives Bootstrapped only when no other source shows money (GoodScore: Tracxn says unfunded, the
   hand-checked file says Series A, so Series A wins).
5. **Headcount number vs band.** With a LinkedIn record the number is the member count ("698 employees") and the band is computed from it, as the
   golden cases do. LinkedIn's own self-declared band for that company is 201-500. The spec says "LinkedIn company page headcount band"; say if
   you want the self-declared band instead.
6. **Bands outside `rules.headcount_bands`.** A bucket that does not fit one band is reported as it is, not squeezed: Wellfound "5000+" -> "5,001+",
   Cutshort "20-100" -> "20-100". The dashboard filter should tolerate a value outside the list.
7. **"JD never names the company"** fires only on a complete JD and accepts the name, any distinctive word of it, its initials or its website
   label. Companies whose brand differs from the posted legal name (Bundl Technologies / Swiggy) will get one signal and a website visit. It was
   not measured on real JDs: `cache/li_detail.json` holds 300-character snippets only.
8. **`description_complete`.** Education trusts the flag. If an adapter sets it to True for a truncated JD, a bachelor's-only verdict (a fail) can
   come from half a JD.
9. **`lookup` also confirms weak headcounts on LinkedIn** (see Syneos above). This goes beyond "companies still missing headcount" in the
   contract and spends LinkedIn company views (within `rules.pacing`). Remove `"confirm"` from the LinkedIn step in `company.lookup` if unwanted.
10. `cache/*.json` files I write are now indented JSON (`schema.write_json`); v1 wrote them compact. Same content and keys. New keys: `checked` on
    misses, `linkedin_url` on Wellfound records, `name` / `about` / `website` on LinkedIn records.

## Notes for other agents
- **A (note 15):** answered in item 1 above; `run` no longer adds its own "Headcount not verified".
- **B:** hints I read: `headcount`, `size_band`, `founded`, `industry`, `company_type`, `funding_stage`, `raised_usd`, `about`, `about_long`,
  `website`, `linkedin_url`, `open_roles` (a count, or a list of `{location, industry}`), `open_role_cities`, `open_role_industries`,
  `hiring_for_client`, `confidential`. Not used: `poster_email_domain`, `ambitionbox_reviews`, `badges`, `company_stage`, `yc_batch`.
  LinkedIn job-criteria industries arrive as one comma-joined string; I match a rules industry as one item of that list.
- **D / E:** `company_profile["headcount_band"]` and `["funding_stage"]` are `None` when unknown (show "Not found"). `agency["website_sells_hiring"]`
  can be `None` with `website_checked` True (site opened, unclear).

## Live pages used while developing (ration: 10 per site, 3 on Tracxn, 5 LinkedIn company pages)
Wellfound 3, AmbitionBox 6, LinkedIn company pages 4 (no wall seen), Tracxn 3, company homepages 4 (abcconsultants.in twice, goodscore.app,
mudrex.com which reset the connection). No LinkedIn job search. The live trials used their own budget file `cache/budget_smoke_C.json` and wrote
6 real records into `cache/` plus `cache/company_website.json`.

## Not tested / known gaps
- **LinkedIn wall**: no wall appeared in 4 page loads, so `linkedin_wall` is tested with synthetic inputs only (HTTP 999 / 429, authwall redirect,
  sign-in title). The real wall page may look different.
- **Tracxn 429 and the DuckDuckGo address search** are tested against fakes only. The search was never run live; expect it to fail unattended
  after a few queries, in which case the company is left for a later run.
- **`lookup` at scale**: the largest live call was 4 companies / 7 pages. The full pacing budget (80 Wellfound, 60 AmbitionBox, 80 LinkedIn,
  12 Tracxn pages) was never spent in one run, and `enrich.run` with `ctx.live=True` was run only against a fake network.
- **AmbitionBox and LinkedIn over plain HTTP** worked today; v1 needed a headless browser for both. If they start refusing, the site stops
  with "blocked (HTTP ...)" and coverage drops; there is no browser fallback.
- **Wellfound slug guessing** ("acme-labs", "acmelabs") was not exercised live; only a known address was.
- **Many-open-roles signal**: no adapter sends `open_roles` yet, so only `hiring_for_client` (Cutshort) can fire it in practice.
- **Education on full real JDs**: the extra cases are written in the style of Indian startup JDs, plus three sentences from real LinkedIn
  snippets. No full real JD set was available to measure false positives. "MBA not required" reads as `masters_preferred` (it passes either way).
- A miss record is never retried. Delete the `{"miss": true}` entry to look a company up again.
