# Sprint 1 plan: Bay Area Transit Demand Forecasting

CS 163, Fall 2026. Written retrospectively on 2026-12-05 for the Sprint 1 planning assignment. It's
a plan, not a record of what happened during Sprint 1.

## 1. Team and project
| Item | Details |
|---|---|
| **Project** | Bay Area Transit Demand Forecasting |
| **Team** | `team15`, an individual project: Dhruv Punit Shah (GitHub: Dhruv-cs50) |
| **Sprint Lead** | Dhruv Punit Shah |
| **Interest area** | Forecasting public-transit ridership in the Bay Area, starting with BART |
| **Data access** | BART's monthly origin-destination ridership workbooks: **confirmed** by manual download. Automated download: **blocked** (bart.gov returns HTTP 403 to scripts). |
| **Setup blocker** | The course organization repository and board can't be set up until Dhruv-cs50 joins `sjsu-cs163-f26`. |

## 2. Problem statement
Planners need to know how many riders to expect at each BART station in the coming months. This
project forecasts each station's monthly ridership six months ahead, and checks those forecasts
against a simple "same month last year" baseline on months the models never saw. It forecasts
demand. It doesn't explain what causes ridership changes, or predict crowding on individual trains.

Planners are the *intended* users, but none were interviewed, so Sprint 1 must check that need.

## 3. Heilmeier questions
1. **What are we trying to do?** Predict how many people will use each BART station in each of the
   next six months, and how uncertain each prediction is.
2. **How is it done today, and what are the limits?** BART publishes past ridership, but no public
   station-level forecast was found. Reusing last year's numbers misses trends, such as the
   recovery after the pandemic. Sprint 1 checks how planners forecast today.
3. **What's new, and why might it work?** Several methods (a seasonal baseline, SARIMA, Prophet and
   a pretrained time-series model) are compared on the same stations and held-out months, using
   rules set before any results are seen. Monthly station ridership has strong yearly patterns
   that these methods are built for.
4. **Who cares, and what difference would success make?** Planners and analysts would get a tested
   monthly outlook for each station. Riders could benefit later if the forecasts feed service or
   trip-planning tools.
5. **What are the risks?**
   - Data access is manual only.
   - The 2020-21 pandemic years break the pattern.
   - The models might not beat the baseline.
   - Each station has few monthly data points.
   - Test months could leak into choices made while building models.
6. **What resources are needed?** BART workbooks (downloaded manually), a laptop with Python, about
   10-12 hours a week, and outside review from the instructor or a classmate. No paid computing.
7. **How long will it take, and what must Sprint 1 show?** The semester. By September 15: checked
   data for all 50 stations, a baseline score on a held-out period, and written evaluation rules.
8. **What evidence would show success?**
   - **Along the way:** checked station-month data and a baseline score.
   - **At the end:** a model that beats the baseline on months never used for tuning, with error
     shown for each station and checked uncertainty ranges.

## 4. Claim type and success criteria
- **Claim type:** predictive.
- **For users:** a planner can see each station's expected ridership six months ahead, with a
  range, and know how much to trust it.
- **Technical:** WAPE on a held-out six-month window, compared with the seasonal-naive baseline.
  Every model uses the same stations and months.
- **By the end of Sprint 1:** checked data for all 50 stations, and the baseline's WAPE on one
  held-out half-year.
- **Failure conditions:**
  - The model can't beat the baseline.
  - Test months were used to make choices while building models.
  - Data can't be traced back to the source workbooks.

## 5. Can we get the data?
| Item | Details |
|---|---|
| **Source** | BART "Ridership" origin-destination workbooks. Manual download is confirmed; automated download is blocked. |
| **Format** | Monthly workbooks with origin × destination sheets, including Total Trips |
| **Unit** | Station-month: trips entering a station in a month. The target is total entries, added up across destinations. |
| **Fields needed** | Month, origin, destination and trips |
| **First test** | Load several workbooks. Confirm 50 stations, no missing months in the window, and totals that match BART's. |
| **Blocker and next step** | Downloads are manual. Record each file's source and checksum. |

## 6. Scope
- **In scope:** monthly forecasts for 50 BART stations, a fair comparison with the baseline,
  uncertainty ranges and reproducible data steps.
- **Out of scope:** VTA, Caltrain, daily or hourly forecasts, and live data feeds.
- **Non-goals:** claims about what causes ridership changes, and crowding on individual trains.
- **Smallest useful evidence:** a baseline score on held-out months, from checked data.
- **When to change course:** if the data can't be loaded and checked for most stations, or there's
  too little history for a fair test, narrow the project (fewer stations, or descriptive analysis).

## 7. Sprint 1 goal
By September 15, show with checked data and a held-out baseline score that forecasting each BART
station's ridership is feasible. Set the evaluation rules before tuning any model.

## 8. Combined Sprint 1 deliverable
One review package with the proposal, a data-feasibility note with checks, the baseline result,
the first evaluation plan, the first risk register, and pitch slides.

## 9. Sprint Lead and review
Dhruv Punit Shah leads. The pull request and the September 15 package are reviewed by the
instructor or a classmate.

## 10. AI assistance
An AI assistant (Claude) drafted this document from the project repository and Dhruv's answers.
[Dhruv: describe what you checked and changed before merging.]

## Sprint 1 board issues
All owned by Dhruv, starting in Backlog, estimated in points (1, 2, 3 or 5).

| # | Issue | Done when | Priority | Points | Depends on |
|---|---|---|---|---|---|
| 1 | Clarify the problem and the intended users | One-page user note; at least one conversation with the instructor or a classmate recorded | High | 2 | — |
| 2 | Download and check the BART data | Workbooks stored with checksums, 50 stations confirmed, totals match BART's | High | 3 | — |
| 3 | Search for related work | A short list of real, cited sources | Medium | 2 | 1 |
| 4 | Choose the baseline and candidate models | Seasonal naive built; SARIMA and Prophet listed as candidates | High | 3 | 2 |
| 5 | Write the success criteria and evaluation questions | Test window and metric committed before tuning | High | 2 | 2, 4 |
| 6 | Write the first risk register (after September 8) | Each risk has a likelihood, impact and mitigation | Medium | 2 | 5 |
| 7 | Draft the proposal and pitch | Both are in the repository | High | 3 | 1-6 |
| 8 | Combine, review and revise | Package reviewed in a pull request | High | 2 | 7 |
| 9 | Write the AI-use note | Section 10 checked and completed | Low | 1 | 7 |
