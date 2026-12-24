# LLM observability

See the cost, speed and quality of your own AI features, and get alerts when they change.

![Calls, problems, latency and cost of the last seven days, by feature and by model](docs/images/main.png)

## What it does

You run AI features in your own app. LLM observability records each model call and shows what the calls cost, how fast they are, and where they go wrong. It is for the developers and product people who look after those features.

- Send calls from Python with one small file, or from any language over HTTP.
- See calls, errors, failed checks, latency and cost over time, by feature and by model.
- Find single calls by feature, by problem or by text, and read the whole prompt and answer.
- Every successful answer goes through six automatic checks: empty, cut off, refused, invalid JSON, repeating itself, or leaking the system prompt.
- Every hour, a scan compares the last day of each feature with the week before and opens alerts.
- Mark answers as good or bad. Let an AI judge a call or a random sample against your own criterion, and see how often it agrees with you.
- Replay a logged input with another system prompt and see what changed.
- Load invented traffic with a planted incident to try all of this.

## How it works

```
your app -> tracer.py or HTTP -> mask secrets, check, price -> Postgres -> dashboard, search
                                                                 |
                                                    hourly scan -> alerts, old calls deleted
```

1. Your app sends a call with its texts, token counts and latency. `tracer.py` does this in the background. If the service is down, it drops calls and logs a warning, and your app goes on.
2. The service runs the checks and works out the cost. It masks emails, card numbers and common kinds of keys before it stores anything.
3. A call has an id from your app. Sending it twice changes nothing.
4. The scan needs 30 calls in each window. A finding needs statistical evidence and a change that is large enough to matter. The limits are in `src/products/llm_observability/data/drift_rules.json`.

![An open alert: failed checks of one feature rose from 1.7% to 17.8%](docs/images/alerts.png)

## Where AI is used, and how it is checked

The dashboard, the checks and the alerts use no AI. AI is used in two places, both started by a person:

- **Judge.** Claude reads one logged call and decides if it meets your criterion. It must quote the output. Code looks the quote up, and a verdict with an invented quote is rejected and never counted. A real quote does not prove that the verdict is right, so compare the judge with your own feedback on the Quality page.
- **Replay.** Claude answers the logged input again. Code runs the automatic checks on the new answer and compares the words. The replay runs on the model of this service, not on yours.

Without an AI key, or when the spending limit is reached, both say why they did not run. Everything else works.

## How good it is

All of this data is synthetic.

| What | Result |
|---|---|
| Automatic checks on 22 labelled outputs | 13 of 15 problems found, no false finding |
| Scan on simulated traffic, a clear change (5 kinds, 10 runs each) | 48 of 50 found |
| Scan on simulated traffic, errors from 2% to 8% with only 60 recent calls | 4 of 10 found |
| Scan on simulated traffic without a change that matters (4 kinds, 10 runs each) | 0 of 40 raised an alert |

```sh
uv run pytest -s tests/unit/test_llm_observability.py -k "labelled or simulated"
```

The simulation has steady traffic without nights, weekends or releases. Real traffic has them, so expect more alerts than here. Small features change unseen, as the third row shows.

The judge and the replay were tested with prepared answers only. Live model output has not been tried.

## Try it with the API

```sh
curl https://app.example.com/api/v1/llm-observability/traces \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"traces": [{"id": "order-7001", "feature": "support-chat", "model": "claude-opus-5-6",
       "input": "Send the invoice to ann@example.com", "output": "I cannot help with that.",
       "input_tokens": 420, "output_tokens": 9, "latency_ms": 820}]}'
```

```json
{"accepted": 1, "duplicates": 0, "expired": 0}
```

```sh
curl https://app.example.com/api/v1/llm-observability/traces/order-7001 -H "Authorization: Bearer $KEY"
```

```json
{"id": "order-7001", "status": "ok", "input": "Send the invoice to [EMAIL]", "cost_usd": "0.0018600000",
 "failed_checks": 1, "checks": {"refusal": "the model declined to answer"}, ...}
```

```sh
curl "https://app.example.com/api/v1/llm-observability/alerts?active=true" -H "Authorization: Bearer $KEY"
```

```json
[{"feature": "message-tags", "metric": "check_failure_rate", "status": "open",
  "message": "Failed quality checks rose from 1.7% to 17.8%", ...}]
```

## Limits

- One request holds up to 1,000 calls and 5 MB. Each text has up to 400,000 characters.
- Calls are kept for 14 days on Free, 30 on Team and 90 on Business. Storage is 50 MB, 500 MB and 2 GB. When it is full, new calls are refused.
- Costs are estimates from Anthropic's list prices of 24 December 2026, for the models in `data/prices.json`. Discounts, batch and fast mode, one-hour cache writes, regional surcharges and tool fees are not included. Other models show "unknown", never zero. A new price list does not change stored calls.
- Alerts are shown in the product only. No email is sent.
- An alert closes when the last day no longer differs from the week before. After some days, a lasting problem looks normal and its alert closes too.
- The refusal check knows English phrases only. The repetition check can also report tables or code that repeat on purpose. No check knows if an answer is true.
- The judge and the replay read calls of up to 200,000 characters. A sample has up to 50 calls, so its result is a rough idea.
- A replay sends one system prompt and one input. It does not repeat tools, images or earlier turns.
- Text search reads the newest 5,000 calls that fit the other filters.
- `tracer.py` keeps up to 10,000 calls in memory while the service cannot be reached. With very long prompts that is a lot of memory; set `max_queue` lower.
- `from_response` reads finished Claude responses. For streaming and for other providers, call `trace.set(...)` yourself.

## Data and privacy

- Stored: prompts, answers, errors, token counts, times, your metadata, feedback, judgements and replays.
- Emails, card numbers, bearer tokens and common API keys are masked first. The masking works by pattern and misses some. Names, addresses and phone numbers are not masked. Do not log what you must not keep.
- Every member and every API key of your organization can read and delete all calls. Other customers cannot.
- A judgement sends the system prompt, input and output of the call to Anthropic. A replay sends the system prompt and the input. Nothing else leaves the service.
- Deleting a call removes its feedback, judgements and replays. Old calls are deleted every hour. Daily backups keep deleted data for up to 14 more days.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/llm_observability/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
