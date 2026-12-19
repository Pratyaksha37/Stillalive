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

## Smart links

`/p/<slug>` wakes a project for a visitor. It is served by a Cloudflare Worker ([`edge/`](edge)) so the link itself never cold-starts, and a built-in version runs in the API for self-hosting.

- Resources wake in dependency order (database, then API, then frontend). A visitor is redirected only when the project's end-to-end check passes, not when the first URL returns 200.
- While the project wakes, the loading page says so plainly. After 3 minutes it shows a fallback such as a recording or screenshots.
- Visitors who arrive at the same time share one wake. A project that woke recently gets a direct redirect.
- Link previews, crawlers and email scanners trigger a free warm-up but aren't counted as visits. Visits are rate-limited per IP and per link, and a failed wake has a cooldown, so nobody can burn your free hours by repeatedly hitting the link.
- Analytics show visits, median wake time, and how many visitors left before the demo was ready.

```bash
cd edge
npm install
npx wrangler secret put EDGE_SHARED_SECRET   # same value as STILLALIVE_EDGE_SHARED_SECRET
npx wrangler deploy                          # set API_URL in wrangler.toml first
```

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
