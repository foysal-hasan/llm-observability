# API of LLM observability

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## LLM observability

| Route | What it does |
|---|---|
| `POST /api/v1/llm-observability/traces` | Send up to 1000 calls, 5 MB together. Known ids are ignored, so sending again is safe. Emails, keys and card numbers are masked before anything is stored. |
| `GET /api/v1/llm-observability/traces` | Newest first. `q` looks for text in inputs and outputs, `problem` for errors or one failed check. |
| `GET /api/v1/llm-observability/traces/{trace_id}` | One call with its texts, cost, failed checks, feedback, judgements and replays. |
| `DELETE /api/v1/llm-observability/traces/{trace_id}` | Deletes the trace with its judgements and replays. |
| `PUT /api/v1/llm-observability/traces/{trace_id}/feedback` | Says whether the output was good. It replaces earlier feedback on this trace. |
| `POST /api/v1/llm-observability/traces/{trace_id}/judgements` | The AI judges in the background. Read the trace until the judgement is no longer `working`. |
| `POST /api/v1/llm-observability/traces/{trace_id}/replays` | Runs the logged input again in the background, on this service's model and your AI allowance. |
| `POST /api/v1/llm-observability/samples` | Judges a random sample of recent successful calls in the background. |
| `GET /api/v1/llm-observability/samples/{sample_id}` | The verdicts of a sample so far, and the share that passed. |
| `GET /api/v1/llm-observability/agreement` | How often the AI judge agrees with your team's feedback. |
| `GET /api/v1/llm-observability/overview` | Calls, errors, failed checks, latency and cost: in total, over time, by feature and by model. |
| `GET /api/v1/llm-observability/features` | The names of up to 200 features that have traces. |
| `GET /api/v1/llm-observability/scan` | The last scan, with what it found for each feature. |
| `POST /api/v1/llm-observability/scan` | Compares the last 24 hours with the 7 days before. This also happens every hour by itself. |
| `GET /api/v1/llm-observability/alerts` | Newest first. `active=true` leaves out resolved alerts. |
| `POST /api/v1/llm-observability/alerts/{alert_id}/acknowledge` | Marks an open alert as seen, with your name. It still closes by itself. |
| `POST /api/v1/llm-observability/demo` | Adds about 2500 invented traces with a planted incident. Their ids start with `demo-`. |
| `DELETE /api/v1/llm-observability/demo` | Deletes the invented traces and nothing else. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |
