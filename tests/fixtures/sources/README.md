# Source fixtures

Real responses saved on 19 Dec 2026 during the rationed live runs, cut down to a few records each.
Removed before saving: recruiter / hiring-manager / founder records, email addresses, phone numbers, LinkedIn tracking ids.

| File | What it is |
|---|---|
| wellfound_listing.html | `wellfound.com/role/l/product-manager/bangalore`: `__NEXT_DATA__` with 5 startups and their jobs |
| wellfound_unknown_slug.html | `wellfound.com/role/l/strategy/india`: the generic list Wellfound serves for a role page it does not have (no `SeoRoleKeyword`) |
| wellfound_job.html | the schema.org JobPosting block of one Wellfound job page |
| yc_listing.html, yc_job.html | `ycombinator.com/jobs/role/product-manager/india` (6 postings) and one job page (`data-page` JSON) |
| cutshort_listing.html | `cutshort.io/jobs/product-manager-jobs-in-bangalore-bengaluru`: 5 jobs, one with pay shown as "Best in industry" |
| ats_greenhouse.json, ats_lever.json, ats_ashby.json | public board JSON of 6sense (Greenhouse), FamPay (Lever), Apollo (Ashby): 2-3 jobs each |
| instahyre_search.json, instahyre_job.html | the public job-search JSON (5 cards) and the JobPosting block of one job page |
| iimjobs_search.json, iimjobs_job.html | `gladiator.iimjobs.com/job/search` as received by the search page with "Last Week" applied, and one job page's JobPosting block |
| linkedin_search.html | 6 cards of the logged-out search page for the Generalist boolean string (India, past week) |
| linkedin_job.json, linkedin_company.json | what the adapter's page scripts (`DETAIL_JS`, `COMPANY_JS`) returned for one saved public job page and its company page |
| naukri_blocked.html | the "Access Denied" page Naukri served to headless Edge |
| naukri_search_synthetic.json | **synthetic**, hand-made from v1's field names: Naukri refused every live request, so no real body exists |
