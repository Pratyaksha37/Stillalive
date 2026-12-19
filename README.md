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

## Budgets and warm windows

Render's 750 free instance hours are shared by every service in a workspace. Stillalive records when each sleeping service was awake because of a wake, a warm-up or an observed visit. From that it forecasts the month: hours used, the current rate of visits, and the hours planned by warm windows.

- **Warm windows** are opt-in periods, such as weekday office hours, when a project's sleeping services stay awake. They are set in your own time zone and handle daylight saving time.
- **Applied today** is a one-click boost: the project stays warm from 09:00 to 18:00 for the next 72 hours.
- Windows are planned against a cap of 90% of the allowance. If the forecast won't fit, windows are dropped in project-priority order and the reason is logged. A warm-up that would push the account over the cap is never started. You get an alert at 80% use.

## Migrating before a fixed expiry

Free Render Postgres databases expire 30 days after creation. Ten days before the expiry date, Stillalive proposes a migration:

1. **Check:** the database size must fit the free tier, and the extensions it uses must exist on the new database. If not, the migration is refused with the reason and a provider without a fixed expiry is suggested.
2. **Approval 1:** back up with `pg_dump`, create a new free database, restore, and compare every table by row count and an order-independent checksum. If anything differs, only the new database is deleted. The original is never modified.
3. **Approval 2:** switch the app. The connection-string environment variable on the Render service is updated and a deploy starts. The previous value is stored encrypted, so **Undo switch** can put it back.

Each step commits before the next one starts, so a worker restart picks up where it stopped.

## Supported platforms

| Platform | Failure | What Stillalive does |
| --- | --- | --- |
| Render web service | Sleeps after 15 min idle | Tracks the idle clock; wakes it with an uncached request |
| Render Postgres | Expires 30 days after creation | Reads the expiry date from the API; alerts at 7 days, 72 hours and 24 hours |
| Supabase | Paused after 7 days of low activity | Runs a read-only query every 3 days |
| Qdrant Cloud | Suspended after 1 week, deleted 3 weeks later | Lists collections and reads one point every 3 days; deletion alerts are marked urgent |
| Railway | Sleeps after minutes without outbound traffic | Reads deployment state; wakes on demand |
| MongoDB Atlas | Paused after 30 days without connections | Connects and reads one document every 10 days; resumes a paused cluster on request |
| Neon | Scales to zero, resumes in milliseconds | No action needed; warns at 80% of the monthly compute allowance |

When a resource is already paused, the dashboard shows how to recover it: a Supabase project can be restored within 90 days, and an Atlas cluster can be resumed.

## Also included

- **TLS certificate and domain expiry** for every HTTPS host a project uses, with alerts at 14 days, 7 days and 72 hours. Domains come from RDAP. Platform-managed domains are skipped.
- **Demo login check:** the end-to-end check can sign in first with the demo's published credentials, then reuse the session.
- **Model quota check:** a response showing the demo's own LLM key is out of credit fails as "demo broken: model quota", even when it returns HTTP 200.
- **Status badge** for a README: `/badge/<slug>.svg` shows "verified 2h ago · ready in 4s".
- **Weekly digest** on Monday morning in your time zone: what changed, what is at risk next week, and free hours used.
- **Free-tier advisor:** warns when you add a resource with a fixed expiry.
- **Cold-start trend:** wake time per deploy and commit, with slow boots flagged.
- **Archive mode:** snapshots databases, stops every action and keeps a static record of the project.

## Config as code

Keep projects in a `.lifecycle.yml` file in your repository ([example](examples/lifecycle.yml)) and sync it from the CLI:

```bash
stillalive login --url https://stillalive.example.com --email you@example.com
stillalive validate
stillalive apply --dry-run
stillalive apply
stillalive status
```

Or from a GitHub Actions workflow:

```yaml
- uses: Pratyaksha37/Stillalive@main
  with:
    url: ${{ secrets.STILLALIVE_URL }}
    token: ${{ secrets.STILLALIVE_TOKEN }}
```

## Self-hosting

If you don't want to hand cloud tokens to a hosted service, run the whole stack yourself:

```bash
cp .env.example .env
docker compose run --rm api stillalive gen-key   # paste into STILLALIVE_MASTER_KEY
docker compose up -d                             # dashboard on :3000, API on :8000
```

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
