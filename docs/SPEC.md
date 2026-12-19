# Mesa job sourcing spec (received 19 Dec 2026, verbatim)

Approved decisions that override this text are in docs/DECISIONS.md. Where they differ, DECISIONS.md wins.

```
Mesa job sourcing
Objective and success criteria
Source 20 live, published job openings per batch from job boards. Each one must be a startup role in a function Mesa places candidates in, and posted within the last 7 days.
Why recency matters: a post found on day 7 is about 14 days old by the time we connect with the company. By then the funnel is usually full, so older posts are not worth chasing. 0 - 7 days old is the hard cap. Newer is better.
A batch is done when:
It has 20 unique openings (one row per opening, no duplicates of the same role across boards)
Every opening passes all hard filters in the next sections
Every row has a working link to the original post and the post date
Role families and keyword map
We source from four role families, split into 10 sourceable roles. A posting qualifies if its title matches a keyword in the “Search titles” column and does not hit any exclude keyword. Use these strings exactly in scripts and board searches.
#
Family
Role
Level
Search titles (match any)
1
Generalist / Business
Founder’s Office
Senior
Founder’s Office, Founders Office, Office of the CEO, Office of the Founder
2
Generalist / Business
Chief of Staff
Senior
Chief of Staff, CoS, Chief of Staff to CEO
3
Generalist / Business
Entrepreneur in Residence
Senior
Entrepreneur in Residence, EIR
4
Generalist / Business
Strategy
Senior
Strategy Manager, Business Strategy, Strategy and Operations, Strategy & Planning, Corporate Strategy, BizOps, Business Operations Manager
5
Generalist / Business
Program Manager
Junior–Mid
Program Manager, Business Program Manager, Programme Manager
6
Generalist / Business
Operations Manager
Junior–Mid
Operations Manager, Business Operations, Ops Manager, City Manager, Category Manager
7
Generalist / Business
Revenue
Junior–Mid
Revenue Manager, Revenue Operations, RevOps, Revenue Growth Manager
8
Product
Product Manager
APM to Lead
Associate Product Manager, APM, Product Manager, Senior Product Manager, Lead Product Manager, Group Product Manager
9
Marketing
Growth and Marketing
Junior–Senior
Growth Manager, Growth Lead, Marketing Manager, Brand Manager, Product Marketing Manager, Performance Marketing Manager, Head of Growth
10
Sales and Partnerships
BD and Partnerships
Junior–Senior
Business Development Manager, Partnerships Manager, Strategic Partnerships, Alliances Manager, Key Account Manager, Enterprise Sales Manager, Sales Manager

Exclude if the title contains any of: Finance, Accounts, FP&A, Analyst (Finance), Designer, UI, UX, Engineer, Developer, SDE, Data Scientist, Technical Product Manager, Technical Program Manager, TPM, Recruiter, Talent Acquisition, HR, Customer Support, Customer Service, Telecaller, Inside Sales Executive, Field Sales Executive, Intern, Trainee.
Notes for edge cases:
“Business Analyst” posts qualify only when the JD describes strategy or ops work, not SQL or reporting work.
Product roles stop at Group PM. Director of Product and VP Product are above our range.
“Head of” titles qualify only in Marketing and Growth (row 9), where startups often use them for mid-level roles.
Hard filters
A posting must pass all seven filters. If any one fails, drop it. If the post doesn’t say (for example, no CTC listed), the filter passes unless the table says otherwise.
Filter
Keep
Drop
How to check
1. Company type
Startups and new-age, founder-led companies, including ones that have scaled (Zomato, Blinkit, Swiggy-type)
MNCs, legacy corporates (airlines, banks, conglomerates, IT services), PSUs
Company page: founding year, funding stage, founder-led
2. Company size
Up to 1,000 employees
Over 1,000 employees (except the scaled startups in row 1, see open questions)
LinkedIn company page headcount band
3. Post age
Posted 0–7 days ago (newer is better)
Older than 7 days, or a repost whose original date is older than 7 days
Board’s “posted” date; use “past week” or “last 7 days” filters
4. Location
Tier 1 cities: Bengaluru, Mumbai, Delhi NCR (Delhi, Gurugram, Noida), Hyderabad, Chennai, Pune, Kolkata, Ahmedabad. Also remote roles open across India
Tier 2 and 3 cities (Indore, Patna, Lucknow, Jaipur, Bhopal, etc.) and roles based outside India
Location field in the post
5. Education
Master’s or MBA required, or “Bachelor’s + Master’s”, or MBA preferred
JDs that ask only for a bachelor’s degree
Search JD text for: MBA, PGDM, Master’s, post-graduate
6. CTC
20 LPA or higher, or CTC not listed
Listed CTC (or top of the listed range) below 20 LPA
Salary field or JD text
7. Not an agency
The hiring company posts its own role
Staffing, recruiting, HR consulting or placement firms posting for a client
Agency checks below

Agency checks. Drop the post if any two of these are true:
Company name contains: Consultants, Consulting, Staffing, Placement, Manpower, Recruitment, HR Solutions, Talent, Search
LinkedIn industry is “Staffing and Recruiting” or “Human Resources Services”
JD says “our client”, “for a leading”, “hiring for one of”, “confidential”, or doesn’t name the company
The same company has many open roles across unrelated industries or cities
The company website sells hiring or recruitment services
If only one is true, open the company website. If it sells a product or service other than hiring, keep it.
Sources and search strings
Use at least four boards per batch, so the 20 roles don’t all come from one place. Startup-heavy boards come first.
Board
Why
Date filter
Wellfound (AngelList Talent)
Almost all listings are startups
Sort by newest; check the posted date
IIMJobs
MBA-level roles, often with CTC listed
“Last 7 days”
LinkedIn Jobs
Widest coverage; boolean search works
Date posted: Past week
Instahyre
Many funded startups; CTC is often shown
Sort by newest
Cutshort
Startup-focused
Sort by newest
Naukri
Volume; needs strict agency filtering
Freshness: Last 7 days
Y Combinator Work at a Startup
YC companies only, India filter
Check the posted date

Boolean strings (paste into LinkedIn or Naukri keyword search; split by family to stay under length limits):
Generalist:  ("Founder's Office" OR "Founders Office" OR "Chief of Staff" OR "Entrepreneur in Residence" OR "Strategy Manager" OR "Strategy and Operations" OR "BizOps" OR "Program Manager" OR "Operations Manager" OR "Category Manager" OR "Revenue Manager" OR "Revenue Operations") NOT (Technical OR Engineer OR Finance OR Recruiter OR Intern)

Product:     ("Associate Product Manager" OR "Product Manager" OR "Senior Product Manager" OR "Lead Product Manager" OR "Group Product Manager") NOT (Technical OR Director OR VP OR Intern)

Marketing:   ("Growth Manager" OR "Growth Lead" OR "Marketing Manager" OR "Brand Manager" OR "Product Marketing Manager" OR "Performance Marketing" OR "Head of Growth") NOT (Designer OR Intern OR Executive)

Sales/Partnerships: ("Business Development Manager" OR "Partnerships Manager" OR "Strategic Partnerships" OR "Alliances" OR "Key Account Manager" OR "Enterprise Sales Manager") NOT (Telecaller OR "Inside Sales" OR "Field Sales" OR Intern)
For a script, add the board’s own filters: location set to the tier 1 cities plus Remote (India), and date set to the past 7 days. On LinkedIn the URL parameter f_TPR=r604800 sets “past week”.
Qualification checklist and output format
Run the checks in this order. The cheapest checks come first, so most rejects drop out early.
Title matches a role in the keyword map and hits no exclude keyword
Posted 0–7 days ago
Location is a tier 1 city or remote in India
Listed CTC is 20 LPA or higher, or not listed
JD asks for a Master’s or MBA, or Bachelor’s + Master’s
Company is a startup with up to 1,000 employees
Company is not a staffing or recruiting agency
Not already in this batch or an earlier batch (same company + same title)
Output: one row per opening, with these columns.
Column
What to fill
Company
Company name as on its own site
Role title
Exact title from the post
Role family
One of the 10 roles in the keyword map
Level
Junior, Mid or Senior
Location
City, or Remote
Posted date
Date posted (YYYY-MM-DD)
Age on sourcing day
Days between the posted date and today
CTC
As listed, or “Not listed”
Education asked
Master’s/MBA required, preferred, or not stated
Headcount band
From LinkedIn, e.g. 51–200
Funding stage
Seed, Series A–D, late stage, or bootstrapped
Source board
Where it was found
Link
Direct link to the post
Notes
Anything borderline, such as an agency doubt or a missing CTC

Sort the final list by posted date, newest first.
```
