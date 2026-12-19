# Stillalive

Free-tier platforms each fail in their own way: a Render web service sleeps after 15 idle minutes, a Supabase project is paused after a week of low activity, a Qdrant Cloud cluster is suspended and then deleted, and a Render Postgres database expires 30 days after it is created. URL pingers don't catch most of these.

Stillalive knows each platform's rule. It tracks every resource's state and its next risk with a date, does the smallest real activity the platform counts before the deadline, and alerts you early when it can't prevent the risk. Every action is logged with the reason it ran and how to undo it.

## How it works

```
dashboard (Next.js) ─┐
                     ├─► API (FastAPI) ─► Postgres: state, events, jobs, rules
CLI / config ────────┘                       ▲
                                             │
                     worker ─► policy engine ─► adapters ─► provider APIs
                        └─► alerts (email, Telegram)
```

- **Rules** live in [`rules.yaml`](backend/stillalive/rules/rules.yaml). Each rule is versioned and links to its source. A rule not re-verified for 30 days is flagged for review.
- **The policy engine** turns a rule plus the last real activity into a state, a next risk and its date, and a keep-safe due date with a margin (day 3 of a 7-day window).
- **Adapters** are the only code that holds credentials or calls providers. Keep-safe actions run real reads, such as a SQL query or a vector scroll, never a cached HTTP 200.
- **Jobs** are stored in Postgres with idempotency keys, so retries never act twice. Failed jobs retry with exponential backoff and jitter. A job that keeps failing sends an alert instead of retrying forever.
- **Credentials** use envelope encryption: each credential gets its own AES-256-GCM data key, wrapped by a master key (local, or AWS KMS). Every decryption is written to the audit log.

## Supported platforms

| Platform | Failure | What Stillalive does |
| --- | --- | --- |
| Render web service | Sleeps after 15 min idle | Tracks the idle clock; wakes it with an uncached request |
| Render Postgres | Expires 30 days after creation | Reads the expiry date from the API; alerts at 7 days, 72 hours and 24 hours |
| Supabase | Paused after 7 days of low activity | Runs a read-only query every 3 days |
| Qdrant Cloud | Suspended after 1 week, deleted 3 weeks later | Lists collections and reads one point every 3 days; deletion alerts are marked urgent |

## Running locally

Requirements: Python 3.11+, Node 22, Postgres 16.

```bash
cd backend
uv venv && uv pip install -e ".[dev]"
cp ../.env.example .env            # set STILLALIVE_MASTER_KEY from `stillalive gen-key`
stillalive migrate
stillalive api                     # http://localhost:8000/docs
stillalive worker                  # in a second terminal
```

```bash
cd dashboard
npm install
npm run dev                        # http://localhost:3000
```

## Tests

```bash
cd backend && pytest
```

Adapter tests run against recorded provider responses, so a provider API change shows up in CI before it reaches users.

## Guardrails

- Only official APIs are used. Stillalive never scrapes dashboards or logs in with your password.
- Keep-safe actions run at the longest safe interval and never in a loop. Nothing is kept warm around the clock.
- Actions can be paused for one resource or for everything. Paused resources are still observed and still alert.
- When a provider's status page reports an incident, actions and alerts are held and labelled, so an outage isn't mistaken for a broken resource.
