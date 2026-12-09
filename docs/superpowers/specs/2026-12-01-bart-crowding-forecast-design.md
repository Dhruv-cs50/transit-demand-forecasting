# BART crowding estimates for the route assistant: design

Date: 2026-12-01. Branch: `design/bart-crowding`. Status: **approved by the user. Nothing is
built.** Approval covers the design, not cloud spending (§9) or going live (§11, Phase 4). Decisions marked **(user)** are the user's. Those marked **(design)** are the
designer's proposals and can be changed.

## 1. Intent and why

Help **daily riders** choose a route for a given day. (user) The assistant keeps ranking
trips fastest first and adds a crowding estimate, which never changes the order. (user,
"fastest, with crowding shown")

The forecasts must be checkable. Forecast a month from data that ends about a month before
it starts (data through October 31 for December), wait for the real data, measure the
error, then improve the model. (user) The user wants the project to help people in the Bay
Area, so an honest estimate matters more than a confident one.

"Improve the services" is read as improving this app. We do not control agencies'
schedules. (design; told to the user, not disputed)

## 2. Goals, non-goals, anti-goals

**Goals**
- Estimate riders per hour on each BART track section and direction, for each day of a month.
- Show a crowding label and the estimate on BART trips in the assistant.
- Save every forecast before the days it covers. Score it against the actual data and a
  simple baseline, and publish the result whether it is good or bad.
- In early January 2027, once December's file is available, report a December 2026 replay
  from an October 31 cutoff, labelled **backtest**. (user's example; the label is design)
- Aim for January 2027 as the first full live month. Its forecast uses data through
  November 30 and must be saved before January 1. This is a target; if it is missed, the
  first full live month is February 2027. (design)

**Non-goals for this version**
- Crowding for VTA or Caltrain. We have found no hourly data. (design; told to the user)
- Seat availability, or crowding for a single train or car. (design)
- Delay or reliability prediction, a live vehicle map, and refreshing the existing monthly
  forecasts. These are separate projects.
- Uncertainty bands on crowding. The scorecard shows typical error instead. (design)
- Changing Google's routes or the assistant's ranking.

**Anti-goals (failure even if it runs)**
- A label changes the order of trips, or a reader could take it to mean seats are available.
- Estimated section riders are presented as measured crowding.
- A backtest is presented as a live forecast, or a bad month is hidden, deleted or overwritten.
- Anyone works around BART's automated-download block.
- The existing monthly data, gates, API, leaderboard or site numbers change.
- A missing or broken crowding file slows or breaks a trip answer.

## 3. What we know, and what is unconfirmed

| Item | Status |
| --- | --- |
| BART hourly origin-destination files | BART's ridership page has described columns for date, hour, origin, destination and number of exits, usually out by the 5th of the next month. **The 2026 files are unconfirmed, and we do not have any files.** |
| Automated download | bart.gov answers automated requests with 403. A person downloads each file in a browser and uploads it. We can ask BART for an approved feed. |
| Whether `Hour` is the entry or exit hour | **Unconfirmed.** "Number of Exits" suggests exit hour. It changes when riders are placed on each section (§6). |
| Licence | A cached page names a Creative Commons Attribution licence. **Confirm it before publishing.** |
| Train length by trip | **No reliable source found.** This rules out labels based on seats or capacity. |
| Live crowding | BART's trip-update feed (`api.bart.gov/gtfsrt/tripupdate.aspx`) works without a key. At 2 AM on 2026-12-01 it had one trip and no occupancy data. That is inconclusive. |
| BART's crowding charts | Based on schedules, not live counts. They are a rough plausibility check, not ground truth. |
| Route data | `TripOption.legs` is designed to carry the agency, line, stops, times and headsign. Google can omit fields, so each leg must be checked. |

## 4. Approaches considered

1. **Past averages by section, weekday and hour.** Simplest, but misses growth and holidays.
   **This is the baseline, and the fallback.**
2. **Forecast each station's daily riders, then split them with past hour and destination
   patterns and assign them to sections. Chosen. (user)** It needs about 50 forecasts, and
   each step can be checked. Its weak point is a day with unusual travel patterns.
3. **Forecast every origin, destination and hour.** About 50,000 series, many sparse. It is
   slower, costlier and harder to explain. Rejected.

The user accepted the recommendation that approach 2 must clearly beat approach 1, and that
approach 1 is used if it does not.

## 5. Data

- **Scope:** January 2022 onward, all 50 stations, with 2019 and earlier left out. This
  matches the monthly model and avoids the 2020-21 gap. (design)
- **History needed:** January 2022 through October 2026, for the fixed periods in §7. If any
  of it is missing, stop and tell the user; do not quietly shorten the evaluation. (design)
- **Day:** a service day runs from 03:00 to 02:59 Pacific, so late-night trips stay with the
  evening before. Keep the original date and hour. Handle clock changes explicitly. (design)
- **Month ends** (clarified while planning, after approval; design): in a calendar-dated file,
  the last service day's 12-3 AM trips are in the next month's file. Waiting for that file
  would delay every forecast by a month. Forecasts therefore use only rows dated on or before
  the cutoff, and models fit through the last full service day. The first score leaves out
  the incomplete last day for both methods and shows the days covered. A `completed` score
  covering every day is added when the next file arrives, without replacing the first. The
  test scores 91 of its 92 days because October 31, 2026 is left out.
- **Station-day riders:** trips that start at a station in a service day. If `Hour` is the
  exit hour, assign by the recorded service day and document the midnight edge cases.
- **Checks before a file is used:** expected columns, known stations (four-letter codes map
  through `bart_stations.py`), no duplicate rows, no negative counts, every date present, and
  no future dates. After confirming what the hourly files count, compare their monthly
  origin-destination totals with the workbooks' `Total Trips` sheet. That sheet holds actual
  monthly counts and is the source of the existing `ridership` data (`data/MANIFEST.md`).
  Do not rebuild totals from the average-day sheets, because that adds a false mismatch. The
  documented workbooks end in December 2025, so they cannot check the 2026 files. Report any
  difference. Set a tolerance before any model is scored, and do not force a match.
- **Unusual days** (holidays, outages, strikes) stay in the scores. They can be flagged but
  never dropped to improve a result.
- **Who provides it:** the user downloads the files for January 2022 - October 2026, then
  November 2026 once it is out. They have not set a date for the first set. (user,
  2026-12-01) The user agreed to look for these files; their existence is still unconfirmed.
- **Storage:** raw files stay out of git, with their sha256, source and download date
  recorded. Everything for this feature goes in a **new, separate bucket** with public access
  blocked. Two reasons rule out the existing bucket. Its ingest account can overwrite or
  delete anything in it, and old versions are deleted after 30 days. Its ingest job also
  treats every file under `raw/` as an input, so a new file there would trigger a BART
  rebuild. The existing bucket, job and accounts do not change. (design)

## 6. Forecast method

1. **Station-day forecast.** Compare two models on daily station riders:
   - SARIMA with a weekly season, plus yearly and holiday terms known in advance;
   - Prophet with weekly and yearly seasonality and holidays.

   Choose **one** model for all stations, using the selection months only (§7). Forecasts
   cannot be negative. The current 12-month SARIMA order is not reused. Chronos is out of
   scope. (design)
2. **Split riders by hour and destination.** For each origin station and day type (weekday,
   Saturday, or Sunday and holidays), use shares from the weeks before the cutoff. The
   builder chooses the look-back and smoothing on the selection months. Shares for each
   origin and day type add up to 1.
3. **Assign riders to sections.** A section is two neighbouring stations in one direction.
   Use a deterministic, schedule-based path for each origin and destination, and scheduled
   run times to place riders in an hour on each section. If `Hour` is the exit hour, work
   backwards; if it is the entry hour, work forwards. Add together riders on all lines that
   share the section, because the data cannot say which line they took. The schedule is an
   input known in advance, so a forecast may use a schedule for its target dates if that
   schedule was published before the forecast was created. Save the exact schedule with each
   forecast, and **use that same schedule to reconstruct the actuals it is scored against**.
   This keeps schedule changes out of the score, but the result may differ from the service
   that ran. For backtests, use an archived schedule only if its publication date is known
   and comes before the forecast would have been made. Otherwise, use one documented network
   for every backtest and state that limitation. Note in the scorecard when the schedule
   version changes. Include the Antioch extension and the Oakland Airport connector with their transfers.

A forecast may not use ridership data from after its cutoff. This covers its fitted
parameters, shares and label thresholds. Look-backs, smoothing and the choice of model are
fixed on the selection months, before any comparison month (§7). Schedules follow the rule
above.

**Baseline.** Average the recent comparable days' section riders for the same section,
direction, hour and day type, using the same cutoff and assignment code. Use each weekday
separately. Treat holidays as Sundays. Choose its look-back on the selection months too,
so it gets a fair chance.

### Two forecast types

- **Month-ahead:** uses data through the end of month M-2 for all of month M. This is the
  headline forecast, with every day 31 to 62 days after the cutoff. It uses no weather.
- **Refreshed:** created in month M after the M-1 file arrives. It covers only the days that
  remain. It is stored and scored separately, and never replaces the month-ahead forecast.
  **Riders do not see it in the first release.** The month-ahead test says nothing about
  forecasts made from newer data. Riders can see a refreshed forecast only after it passes
  its own test against a baseline with the same cutoff, using realistic file-arrival dates,
  and the user approves.

The user was told the refreshed forecast could use weather, events and alerts. We have no
evidence that these help at daily level, so this version leaves them out. Weather and events
can be added only after a separate test shows that they help, using forecasts available at
the time rather than later observations. Alerts stay a live notice. (design)

## 7. Evaluation

**What "actual" means.** The files give actual station-day and origin-destination riders.
They do not measure riders on a section. Section "actuals" are observed trips put through
the same assignment method, and are called **reconstructed** everywhere. Section scores
test the trip forecast and not whether the assignment is right. They say nothing about
crowding on an individual train.

The periods are fixed now, before we have any data. Each covers whole months, and each
month is forecast from a cutoff at the end of month M-2, with the model refitted each time.

| Period | Target months | Used for |
| --- | --- | --- |
| **Selection** | July 2024 - June 2025 | Choose the model, look-backs and smoothing. Freeze them afterwards. |
| Gap | July 2025 | Not scored. August 2025 forecasts use data through June 2025, so this keeps every selection result inside their cutoff. |
| **Comparison** | August 2025 - July 2026 | Rules 1 and 2 below, with nothing retuned |
| **Test** | August - October 2026 | Rule 3 below. Score once, after everything is fixed. |

Selection months are never used in the ship decision. The test ends in October, so November's
data cannot affect which method the December replay uses. That replay stays within its
October 31 cutoff.
- **Primary metric:** WAPE of section-direction-hour riders over operating hours.
- **Also reported:** station-day WAPE, hour-and-destination WAPE, bias, results by month and
  day type, holidays separately, and how often the label matches the reconstructed label.

**Approach 2 ships only if all three hold:**
1. Its pooled comparison WAPE is at least 5% lower than the baseline's, relative to the
   baseline's WAPE (for example, 19% against 20%).
2. It beats the baseline in at least 8 of the 12 comparison months.
3. Its pooled WAPE on the three test months is no higher than the baseline's.

Otherwise the baseline ships. Do not retune after seeing the test result. If the baseline
ships, the site must say so and must not call it the station forecast model. These
thresholds are (design) and are fixed before any score is computed.

**Over time.** Each new month, refit the approved method. This updates its parameters and
does not change its structure. Change the model type, features, look-back or thresholds only
if a challenger passes the 5% and 8-of-12 rules against the current method over 12 months
and then passes a fresh test. One bad month is not enough. The user approves any change
before it goes live.

## 8. The crowding label

**Wording and comparison (user, 2026-12-01):** show how busy this hour is compared with **the same section and direction across the hours it operates in a normal
week**, as *Quieter time*, *Moderate* or *Busy time*, and show the estimated riders per hour.

This replaces the "Quieter than usual / Typical / Busier than usual" labels shown to the
user, for two reasons:
- If "usual" meant the same weekday and hour, past averages would nearly always say
  "Typical", so **the fallback label would tell riders almost nothing**.
- A quiet-for-8-AM train can still be crowded. "Quieter than usual" could mislead a rider.

**Hourly data cannot tell two trains in the same hour apart.** Trips at 8:05 and 8:20 on the
same section get the same label. The user accepted this limit on 2026-12-01. The user's earlier example showed different labels for
those times, and this design cannot do that. Labels differ only when trips use different
hours, directions or sections. A busy section can also have more trains, so a rider count
is not a measure of how full each train is.

- **Thresholds:** the 33rd and 67th percentiles of that section and direction's reconstructed
  hourly riders over the 12 complete weeks before the cutoff. Use every operating hour in
  those weeks, and leave out days with known major disruptions (this affects the thresholds
  only, never the scores). (design)
- **Trip label:** use the highest-level section-hour across all of the trip's BART legs. If
  several share that level, show the one with the most estimated riders. Use each section's
  scheduled time, and name the section and hour shown. The label covers the BART part only.
- **No label:** show "No crowding estimate" when there is no BART leg, any BART leg cannot be
  matched with confidence, the date is not covered, or the data is too old. Never estimate
  from only some of a trip's BART legs.
- **Freshness:** a forecast is used for at most 62 days after its data cutoff. Show the date
  its data ends. In the first release, riders see only month-ahead forecasts (§6).
- **Wording near the label:** "Estimated riders on this section, not seats or a live count."

## 9. Monthly process and saved forecasts

Use a **separate Cloud Run job** with its own service account. It must not change the
existing ingest job. (design)

1. The user downloads each new file, ideally by the 6th and no later than the 10th of the
   following month. (user, 2026-12-01) The user or the job's operator records its source and sha256, and uploads it to the new
   bucket's `raw/` folder. Never overwrite a file. If BART revises one, keep both, and have each
   forecast and score name the version it used.
2. The job checks the file. A failure publishes nothing, keeps the last good forecast and
   logs a clear error.
3. It scores the forecasts for the new month before refitting anything.
4. It refits the approved method, checks the output, saves the next month-ahead forecast
   and, when useful, a refreshed forecast for the remaining days of the current month.
5. It updates the serving pointer last, with a generation check, so that a failed or
   concurrent run cannot replace a good file.

**Each forecast records** its type, data cutoff, creation time, target dates, model settings,
code commit, input hashes, GTFS version and its own sha256. Forecast objects are created
only if their name does not already exist. The job's account must not be able to replace or
delete them; the pointer needs its own separate permission. This protects against mistakes
by the job, but a project owner could still change files, so do not claim that saved
forecasts cannot be tampered with. Do not delete old versions. Do not add a locked retention
policy without the user's explicit approval, because it cannot be undone.

**What counts as live:** a target service day counts only if the forecast object was saved
before that day began. Use the Cloud Storage creation time as proof, not just a timestamp in
the file. A forecast created partway through a month counts only for later days. Everything
else is a backtest. Live results and backtests are never combined, and neither replaces the
other. A controlled manual run counts as live if it follows the same steps, makes a
create-only upload before the day begins, and records a pushed and reviewed commit. The
commit does not have to be on `main`.

**Corrections:** the first valid month-ahead forecast saved for a month is the official one
in the scorecard, even if a bug is found later. Save any correction as a new version that
says what it replaces and why. Riders may see a correction for days that have not started.
The scorecard shows both, with the official one first. The better-scoring version can never
be chosen afterwards.

**Alerts:** report a failed run, a failed file check or a missing file. A file is late if it
has not been uploaded by the 10th of the following month. The design assumes an email to the
project owner. Because that sets up an ongoing notification, confirm the address and channel
with the user before turning it on.

**Cost:** the job runs on demand, with a schedule only if needed. Before any cloud
storage or job is created, measure memory use and run time locally, give the user a monthly
estimate, and wait for their approval. (user) Reuse the existing
budget alert.

## 10. Rider experience and scorecard

The assistant loads a small precomputed file from a read-only serving location. **A rider's
answer never waits for it.** A request may start a background refresh, but both it and any
other request keep using the last good file until the new one is ready. Startup does not wait
for a slow file either. Reading and checking the file must not block other requests. The
current Cloud Run setup has no minimum instances, so a timer may not run between requests:
do not rely on one, and do not change the CPU or scaling settings. Test latency with a
refresh running. The assistant's account can read only the serving and scorecard files. A missing, invalid or old file means "No crowding estimate". The
normal `/chat` answer continues.

Each option in the existing `options` event can have one optional `crowding` object with its
status, label, estimated riders per hour, section, hour, data end date, forecast type and
forecast creation time. Existing fields, option order and older site clients keep working.
The chat panel writes the label directly. **Crowding is not sent to the language model**, so
the explanation and its number checks do not change. (design)

Illustration only; the numbers are made up, and the trips are in different hours:

```
#1  7:52 → 8:24   32 min   BART
    Busy time · about 9,000 riders/hour
    Embarcadero → Montgomery, 8-9 AM · data through Nov 30
#2  9:10 → 9:42   32 min   BART
    Moderate · about 5,000 riders/hour
    Embarcadero → Montgomery, 9-10 AM · data through Nov 30
Estimated riders on this section, not seats or a live count.
```

Labels use text as well as colour, work on a phone, and are readable by screen readers.

**Public scorecard:** for each month and forecast type, show **live** or **backtest**, the
method, the cutoff, the number of days covered, and this model's and the baseline's WAPE for
station-days and reconstructed sections. Keep earlier results. If BART revises its data,
show both the original score and the revised one. Say "waiting for data" until a month's
actuals arrive. Do not add the scorecard to the existing monthly leaderboard.

The job writes the scorecard, and the assistant serves it from a new read-only endpoint that
uses cached data and the existing CORS rules. Both site hosts load it from there, so a new
score, **good or bad**, appears without a deploy. Approval in Phase 4 also covers these
routine monthly forecast and score updates. A change to the method, wording or rules needs
separate approval. (design)

## 11. Delivery order and stop points

| Phase | Result | Stop if |
| --- | --- | --- |
| 0. Data check | Enough files, what the columns mean (including `Hour`), licence, schedule source, and size | Any file from January 2022 - October 2026 is missing, the licence does not allow this use, or the column meanings cannot be confirmed. Ask the user. |
| 1. Offline benchmark | Model, baseline, assignment, selection and comparison results, then one test run; report which method ships | Data or assignment checks fail. Show the user the result. The §7 rules decide which method ships, so this does not wait for another approval. |
| 2. Saved forecasts (private) | New bucket and accounts, job, scoring, and the December replay when its data arrives. Nothing is public. | The user agreed on 2026-12-01 to private storage and a small job in December, **but only after approving a cost estimate (user)**. Until then, create nothing in the cloud. Also stop if the job could change a forecast or use later data. |
| 3. Preview | Assistant labels and scorecard on a non-production preview | Any acceptance check in §12 fails. |
| 4. Live | User approves the preview, then merge and deploy | There is no explicit approval. Earlier standing permission for this repo does not replace it. |

To count January as a full live month, its forecast must pass phases 0-2 and be saved before
January 1. It does not have to appear on the site by then. Do not cut checks to meet the
date.

## 12. Acceptance checks

- The same inputs, cutoff, configuration and environment produce the same forecasts.
- A test that changes data after the cutoff does not change the forecast.
- Station riders are preserved through the hour and destination split. Every valid trip gets
  a complete, connected path. Reported exceptions are counted, not silently dropped.
- Known trips are assigned correctly, including ones with a transfer, the airport
  connector, the Antioch extension, trips that cross midnight, and days when clocks change.
- The benchmark report proves which method passed the rules in §7 and which months it used.
- The existing bucket, ingest job and account permissions have not changed.
- Correcting a forecast does not change the official one or its score.
- Forecasts and their reconstructed actuals use the same saved schedule.
- A second write to a saved forecast fails. Days that had already begun are not scored as live.
- The order and contents of options, apart from `crowding`, match with crowding on, off,
  missing, corrupt and old. The same calls are made to Google and the language model.
- Trips with only VTA or Caltrain, and trips with an unmatched BART leg, show no estimate.
- The existing assistant and forecasting tests pass, and gated BART and Caltrain artifacts
  are unchanged.
- With a refresh running, the assistant still meets its existing warm targets: options in 2.0 s at p50 and 3.5 s at
  p95, and the full answer in 4.0 s at p50 and 7.0 s at p95. Keep to its live rate limit.
- The preview works at phone width with a keyboard and a screen reader. It never claims seats,
  live crowding, better travel times or coverage we do not have.

## 13. Left to the builder

Module layout, file formats, daily model orders and regularisation (chosen on the selection
months only), share look-back and smoothing, the GTFS parser, path tie-breaks, job sizing,
cache timing, and the visual details of the labels and scorecard. Document each choice. Do
not change user decisions, evaluation rules or rider-facing claims without approval.
