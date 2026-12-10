# Route assistant: deploy and operate

The route assistant answers a rider's question ("Mountain View Caltrain to SAP
Center tonight") for BART, VTA and Caltrain. One `POST /chat` runs Gemini call 1
(question to origin, destination, time), one Google Routes call, four context
tools (alerts, weather, events, station context), then Gemini call 2 (a short
explanation, checked sentence by sentence). The reply streams as NDJSON. Code:
[`assistant/`](../assistant/). Design: [the plan](superpowers/plans/2026-11-04-route-assistant.md).

It is a separate Cloud Run service. It shares nothing with `transit-api`, the
ingest job, App Engine or Firebase, and none of them need to change to run it.

## What is deployed

| Item | Value |
| --- | --- |
| Project / region | `cs-163-final-project-tra-f1136` / `us-west2` |
| Service | Cloud Run `transit-assistant`, URL `https://transit-assistant-308878596074.us-west2.run.app` |
| Image | `us-west2-docker.pkg.dev/cs-163-final-project-tra-f1136/transit-repo/transit-assistant:<commit>`, deployed by digest |
| Build | `cloudbuild.assistant.yaml` builds `Dockerfile.assistant` (`python:3.11-slim`, `linux/amd64`, non-root, `assistant/requirements.txt`). Push only |
| Service account | `transit-assistant@cs-163-final-project-tra-f1136.iam.gserviceaccount.com`: `roles/aiplatform.user` (project) and `roles/secretmanager.secretAccessor` on `routes-api-key` and `token-511` only |
| Scaling | `--min-instances 0 --max-instances 2 --cpu-boost`, 1 vCPU, 512 MiB, concurrency 80 |
| Access | `--allow-unauthenticated` (a public page calls it); abuse is bounded by the rate limit and the instance cap |
| Env vars | `GCP_PROJECT`, `VERTEX_REGION=global`, `GEMINI_MODEL=gemini-3-flash-preview` |
| Secrets | `ROUTES_API_KEY` from `routes-api-key`, `TOKEN_511` from `token-511`. There is no Ticketmaster key, so Sharks games come from the NHL schedule only |

**Why `gemini-3-flash-preview` at `global`.** On 2026-11-01 it was the only
Gemini model this project could call, and only at location `global`;
`gemini-2.5-flash`, `gemini-2.5-flash-lite` and `gemini-3-flash` answered 404.
`GEMINI_MODEL` has no default on purpose (the service refuses to start without
it), so changing the model is an env-var change, not a code change. A preview
model can be withdrawn: if `/chat` starts returning the origin/destination form
for every question, check the Cloud Run logs for `extract failed` and re-run the
availability check below.

## Deploy

Run from a clean checkout of the commit you want to ship.

```bash
P=cs-163-final-project-tra-f1136
IMG=us-west2-docker.pkg.dev/$P/transit-repo/transit-assistant

# 1. Build and push, tagged with the commit (about 50 s).
gcloud builds submit --config=cloudbuild.assistant.yaml \
  --substitutions=_TAG=$(git rev-parse --short HEAD) .

# 2. Read the digest of the image you just pushed.
DIGEST=$(gcloud artifacts docker images describe $IMG:$(git rev-parse --short HEAD) \
  --format='value(image_summary.digest)')

# 3. Deploy by digest (a tag can move; a digest cannot).
gcloud run deploy transit-assistant --region us-west2 --image $IMG@$DIGEST \
  --service-account transit-assistant@$P.iam.gserviceaccount.com \
  --max-instances 2 --min-instances 0 --cpu-boost --allow-unauthenticated \
  --set-env-vars GCP_PROJECT=$P,VERTEX_REGION=global,GEMINI_MODEL=gemini-3-flash-preview \
  --set-secrets ROUTES_API_KEY=routes-api-key:latest,TOKEN_511=token-511:latest
```

Later deploys that change only the image can drop the flags after `--image`:
the service keeps its env vars, secrets and scaling.

Confirm what is live:

```bash
gcloud run services describe transit-assistant --region us-west2 \
  --format='value(spec.template.spec.containers[0].image)'
curl -s https://transit-assistant-308878596074.us-west2.run.app/health
# {"status":"ok","model":"gemini-3-flash-preview"}
```

The site panel (Task 7) should be pointed at the service URL after a deploy
only if the URL changed; it does not change between revisions.

### Testing a build without taking traffic

`gcloud run deploy ... --no-traffic --tag <name>` serves the revision at
`https://<name>---transit-assistant-<hash>-wl.a.run.app` while the live revision
keeps serving. Afterwards, deploy the image you want live and then run
`gcloud run services update-traffic transit-assistant --region us-west2 --to-latest`
and check `status.traffic` with `describe`: a `--no-traffic` deploy pins traffic
to the revision that was serving, and removing a tag can create a new revision
from the latest template. Delete test revisions when done.

## Check it works

```bash
URL=https://transit-assistant-308878596074.us-west2.run.app
curl -sN -H 'content-type: application/json' \
  -d '{"message":"Mountain View Caltrain to SAP Center tonight"}' $URL/chat
```

Expect, one JSON object per line: `options` first (with the route options and
`"attribution":"Routes by Google"`), several `text` events (or one `replace`),
`caveats`, then `done` with `latency_ms` per stage. An out-of-bounds message
(below) gives `scope` then `done`; an in-area trip with a missing end ("to SFO")
gives `follow_up`. Smoke test on 2026-11-01 (warm,
revision `00004`, image `e7825ae` (the tag is a pre-rewrite commit id, now `d29d27d`, see docs/commit-id-map.tsv)):

| Question | First `options` | `done` | Notes |
| --- | --- | --- | --- |
| Mountain View Caltrain to SAP Center tonight | 1.5 s | 3.0 s (server total 2.5 s) | Caltrain, VTA, Caltrain options; 8 `text`, no `replace` |
| Diridon to San Francisco Caltrain tomorrow 8am | 1.8 s | 3.4 s | 3 Caltrain options |
| Berkeley BART to SFO tomorrow at 9am | 2.0 s | 4.1 s | 3 BART options |
| `asdf qwerty purple monkey dishwasher` | n/a | n/a | `follow_up` at 1.2 s |

The first request after a scale-from-zero start took 2.3 s to `options` and
6.3 s to `done` (`explain` 3.4 s); warm requests are in the table. A repeated
question inside 10 minutes skips the Routes call (routing cache). That November
figure is from a single request; the December measurement below is slower.

## Saved evaluation and cold start (2026-12-08)

Both runs were made on 2026-12-08 at about 21:08 PST (2026-12-09 05:08 UTC), from a laptop,
against the live service. They used 9 of the 10 questions an hour allowed per address. The raw
results are committed:

- [`eval/results/assistant_eval_2026-12-08.json`](../eval/results/assistant_eval_2026-12-08.json):
  the output of `python eval/assistant_eval.py --api <URL> --out eval/results/assistant_eval_2026-12-08.json`
  (Python 3.11, `assistant/requirements*.txt`). One discarded warm-up, then the 7 questions in
  `eval/assistant_questions.yaml`.
- [`eval/results/assistant_cold_start_2026-12-08.json`](../eval/results/assistant_cold_start_2026-12-08.json):
  one `/chat` request ("Fremont BART to Embarcadero BART tomorrow at 10 am") with the time of every
  streamed event, sent 17 seconds before the evaluation.

**Checks.** All 7 questions passed every check defined for them. The 4 route questions returned
options and met their expectations: agencies, the 12th St destination stop and the departure
window, where the question sets one. Every time in their text matched the options (no
`unverifiable` sentences). The 3 out-of-bounds questions (out of area, driving, nonsense) returned the expected
`scope` reason. The script exits 1 because the latency gate (below) failed.

**Latency, warm (the 4 route questions, n = 4).** Seconds from sending the request:

| | Median | Max | Min | Target |
| --- | ---: | ---: | ---: | --- |
| First `options` | 2.59 | 3.84 | 2.01 | p50 ≤ 2.0, p95 ≤ 3.5 |
| `done` | 4.93 | 5.55 | 4.11 | p50 ≤ 4.0, p95 ≤ 7.0 |

The 3 out-of-bounds answers finished in 1.18–1.50 s (median 1.34 s). With n = 4, the script's
"p95" is only an interpolation between the two slowest of four values, so read the median and
the maximum, not a percentile. On this run the medians missed both p50 targets. The warm-up
("Diridon Caltrain to San Francisco Caltrain tomorrow at 8 am") returned an `options` event with
no routes (`no_routes`) in 2.6 s. It is discarded by design, so it affects no check.

**Cold start.** The probe found the service scaled to zero. The service was not called from this
session before the probe, and the last known requests were about 30 minutes earlier. Cloud Run's
logs were not read (no gcloud session), so the scale-from-zero is inferred from the timings:

| First byte and first `options` | `done` | Server's own total (`latency_ms.total`) |
| ---: | ---: | ---: |
| 8.94 s | 11.92 s | 4.86 s (extract 1.38, routing 0.40, context 0.24, explain 2.84) |

The server's own total for the request was 4.86 s, but the client waited 11.92 s. The difference,
about 7 s, is the instance starting before the request reached the app. So the first request
after an idle period takes about 10 s. For a demo, set `--min-instances=1` beforehand (see
Costs) or send one request first.

## Out-of-bounds questions

The assistant answers only public-transit trips inside the Bay Area. Anything
else gets `{"type":"scope","reason":...,"text":...}` and then `done`, with no
Routes call and no Gemini call 2. Code decides; Gemini never writes the reply:

- **Gemini call 1** classifies. The extract schema has a required `scope`
  (`trip` | `out_of_scope`) and `scope_reason`: `out_of_area` (an end outside
  the Bay Area), `other_mode` (driving, flying, rideshare) or `off_topic`
  (weather, jokes, homework, chit-chat, nonsense, and prompt-injection
  attempts). `outside_place` names the end outside the area; it is used only
  if it is the trip's own origin or destination.
- **The deny-list** (`OUTSIDE_PLACES` in `assistant/scope.py`) is deterministic.
  It checks the extracted origin and destination before routing, so before the
  area suffix is added, even when Gemini said `trip`. It runs on whichever end
  is known, so "to San Diego" is refused rather than asked about. It covers well-known
  places outside the area: Los Angeles/LA, San Diego, Sacramento, Fresno,
  Bakersfield, Stockton, Modesto, Santa Cruz, Monterey, Reno, Lake Tahoe, Las
  Vegas, Portland, Seattle, New York/NYC, Chicago and Yosemite.
  - Matching is case-insensitive and on whole words. "LA" matches in capitals
    only, so "La Honda" is not caught.
  - A name followed by a street word ("Sacramento St", "Monterey Blvd") or
    inside an intersection ("Powell & Stockton") is not caught.
  - Napa is left off on purpose: it is one of the nine counties, and Google
    Routes reaches it by VINE buses that connect to BART.
- **The box guard** checks every option's resolved `origin_latlng` and
  `dest_latlng` after routing (cached routes too). An end outside the box is
  answered as `out_of_area` and no options are shown. The area is three
  rectangles, edges inclusive (`BAY_AREA_BOXES` in `assistant/scope.py`). They
  cover the nine counties and every BART, Caltrain and VTA stop down to Gilroy,
  and leave out Sacramento, Stockton, Davis and Santa Cruz.

  | Box | Latitude | Longitude | Covers |
  | --- | --- | --- | --- |
  | core | 37.1 to 38.5 | -123.6 to -121.55 | the bulk of the nine counties, Antioch, Brentwood and Dixon in; Sacramento and Stockton east of it |
  | north | 38.5 to 38.9 | -123.6 to -122.0 | Sonoma and Napa up to Cloverdale; Davis east of it |
  | south | 36.9 to 37.1 | -121.75 to -121.4 | San Martin and Gilroy; Santa Cruz and Watsonville west of it |

  Geocoding can still land the wrong place inside the area: the
  `, San Francisco Bay Area, CA` suffix once pulled "Los Angeles" into SF. The
  deny-list and Gemini catch such named places before routing.
- **The words** come from a hand-written pool in `assistant/scope.py`, five
  to six variants per reason, picked with `random.choice`. Out-of-area
  variants may name the rider's place, cleaned and cut to 40 characters.
  Every variant points the rider back at what the bot can do, and none
  contains times, numbers (other than in the example question), modes or
  routes. Tests check the whole pool.

## Client address and the rate limit

Each address may ask 10 questions an hour (`RATE_LIMIT_PER_HOUR`). The address
is the **last** `X-Forwarded-For` hop. Cloud Run (direct, no load balancer)
appends the real client address as the last hop and keeps whatever the client
sent before it. Verified on 2026-11-01 against a no-traffic revision with a
temporary log (since removed):

- no client header: `X-Forwarded-For` had 1 hop, the client's address;
- client sent `X-Forwarded-For: 1.2.3.4`: it arrived as `1.2.3.4,<client address>`,
  2 hops, so taking the last hop is correct and the first is forgeable;
- the TCP peer is always a Google `169.254.x.x` address, so falling back to it
  would put every rider in one bucket (it only happens if the header is absent);
- the request also carries `Forwarded`, `X-Forwarded-Proto` and
  `X-Cloud-Trace-Context`.

If a load balancer or Cloud CDN is ever put in front, the last hop becomes the
proxy and the limit must be re-derived (take the hop before the trusted proxy).
The limiter is per instance and in memory: with 2 instances the real ceiling is
20 an hour per address, and a restart resets it.

## Logs

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="transit-assistant"' \
  --limit 50 --freshness=1h
```

Per request there is one JSON line, `{"event":"chat","outcome":...,"latency_ms":{...},"events":{...}}`,
and nothing the rider typed. Verified on 2026-11-01 over 4 answered questions
and 1 follow-up: no question text, no place names, and neither secret value
appears in any log line (checked by searching every line for the exact secret
strings). The 511 `api_key` in the HTTP client's request log is rewritten to
`REDACTED` by `assistant/context_tools.py`. If you add logging, keep it that way:
do not log `message`, `ROUTES_API_KEY` or `TOKEN_511`.

## Rotate a secret

Cloud Run reads `:latest` when an instance starts, so a new secret version
needs a new revision.

```bash
# Routes key: create a new key in the console (API restriction: Routes API only),
# then add it as a new version without putting it in your shell history:
pbpaste | tr -d '\n' | gcloud secrets versions add routes-api-key --data-file=-

# 511 token: request a new one at https://511.org/open-data/token, then:
pbpaste | tr -d '\n' | gcloud secrets versions add token-511 --data-file=-

# New revision picks up :latest.
gcloud run services update transit-assistant --region us-west2 \
  --update-env-vars ROTATED=$(date +%Y%m%d)

# After /chat works with the new values, disable the old version and delete the old key.
gcloud secrets versions list routes-api-key
gcloud secrets versions disable <old-version> --secret=routes-api-key
```

Never paste a key into a file in the repository, a command line argument or a
chat. If a key is exposed, rotate it and delete the old one immediately.

## Costs

Cost per question is small and scales with questions asked, not with time: with
`--min-instances 0` an idle service costs nothing.

- **Cloud Run:** billed only while a request is being handled; the free tier
  covers a course project. `--max-instances 2` caps the spend.
- **Gemini (Vertex AI):** two Flash calls per answered question (at most 120 and
  250 output tokens, thinking off). A follow-up or form costs one call.
- **Google Routes:** one transit `computeRoutes` call per new question (cached
  10 minutes). Routes is billed per request; check the current SKU price and
  free monthly allowance on the Google Maps Platform pricing page.
- **511, Open-Meteo, NHL schedule:** free.
- **Backstops:** the rate limit above, the 500-character message cap, and the
  billing account's "$20 Monthly Budget Alert". A budget alert only emails; it
  does not stop spending. For a hard stop, turn the service off (below).

For a live demo, avoid the cold start and revert afterwards:

```bash
gcloud run services update transit-assistant --region us-west2 --min-instances=1   # before
gcloud run services update transit-assistant --region us-west2 --min-instances=0   # after
```

## Turn it off

Quickest, reversible, keeps the service and its config (callers get 403):

```bash
gcloud run services remove-iam-policy-binding transit-assistant --region us-west2 \
  --member=allUsers --role=roles/run.invoker
# back on:
gcloud run services add-iam-policy-binding transit-assistant --region us-west2 \
  --member=allUsers --role=roles/run.invoker
```

Permanent: `gcloud run services delete transit-assistant --region us-west2`. The
secrets, service account and images stay; delete them separately if wanted. The
site panel should also be hidden or pointed away, so riders do not see an error.
Turning the assistant off does not touch `transit-api` or the website.

## Local run (no keys, no network)

```bash
python3.11 -m venv .venv311 && .venv311/bin/pip install -r assistant/requirements.txt -r assistant/requirements-dev.txt
ASSISTANT_FAKE=1 .venv311/bin/uvicorn assistant.service:app --port 8080
.venv311/bin/python -m pytest tests/assistant
```
