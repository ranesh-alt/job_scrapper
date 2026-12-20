# Approved decisions (19 Dec 2026)

These were approved by the Mesa owner after the spec arrived. Where they differ from docs/SPEC.md, these win. All of them are encoded in `rules.json`.

| # | Topic | Decision |
|---|---|---|
| 1 | Cities | Bengaluru, Mumbai, Delhi NCR (Delhi, Gurugram, Noida), Hyderabad, Pune, plus remote roles open across India. **Kolkata and Ahmedabad are excluded** (Chennai was excluded too until the owner added it back on 20 Dec 2026) even though the spec lists them. |
| 2 | CTC floor | 20 LPA, as in the spec. |
| 3 | CTC ranges | A range passes when its top is 20 LPA or more (e.g. 15-25 LPA passes). Not listed passes. |
| 4 | Experience | No experience cap; the spec has none. Years asked are recorded and feed Level. |
| 5 | Scaled startups over 1,000 people | Use the curated `company.scaled_startups` list in rules.json. Mesa's own company list (Desktop/Company Names.xlsx, cache/target_companies.json) is a startup signal and a tag, but never overrides the MNC / legacy list. |
| 6 | Mesa company list | Tag and filter ("On Mesa list"); not a hard filter. |
| 7 | Cadence | Scrape every 6 hours; build one batch of 20 per day. |
| 8 | Logged-in boards | The owner will sign in himself, in a dedicated browser profile kept on this PC. No password, cookie or code is ever typed by the tool, stored in the repo, or pasted into chat. Adapters must work logged-out where the board allows it and use the signed-in profile when present, within the limits in `rules.json > pacing`. |
| 9 | Hosting | Localhost only for now. Production deploy is a later phase. |

## Carried over from earlier feedback (still wanted)
- Compensation shows only what the employer stated. No pay estimates and no confidence percentages anywhere.
- Each job shows funding stage, work mode (Remote / Hybrid / On-site / Not stated) and a one-line company description.
- Founder's Office and Chief of Staff are visible as their own group in the dashboard.
- "Open in Google Sheets" and CSV download.
- Roles like "Hotel Operations Manager" must never be shown as good jobs (see `quality_guards`).
- Never pad a list. If fewer than 20 openings qualify, say so and show why.

## Principles for every module
1. `rules.json` is the only place a rule value lives. No rule constants in code.
2. Every check returns pass / fail / unknown with a human-readable detail. "Could not check" is `unknown`, never `pass`.
3. A blocked or failing board reports itself (status + reason); it never silently returns less.
4. No fabricated data: a field that was not found is empty or "Not found".
5. Long or rate-limited work is cached under `cache/` and resumable.
