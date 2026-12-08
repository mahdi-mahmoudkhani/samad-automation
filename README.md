# Samad Food Reservation Automation

Automated lunch and dinner reservations for the IUST Samad portal
(`https://stu.iust.ac.ir` / `https://samad.app`). The project ships two
independent implementations plus a shared Tuesday/Wednesday scheduler:

| Version | Entry point | Browser required | Docker image |
| --- | --- | --- | --- |
| Headless Selenium | `main.py` | Chromium/Chrome/Firefox | `Dockerfile` |
| REST API | `api_main.py` | None | `Dockerfile.api` |
| Scheduler | `scheduler_main.py` | Depends on implementation | Both images |

Both implementations log in, select the configured restaurant, open the
upcoming Persian week (Saturday–Friday), wait for the schedule, choose one food
per day and meal type, reserve, and verify every reservation through the
portal.

There is **no logging mechanism** in production: no log files, no console
messages from the application, no debug screenshots/HTML, and no desktop
notifications. Containers use Docker's `none` log driver. Telegram
(`PUSHMORE_WEBHOOK_URL`) is the only reporting channel. Error handling still
works and reports failures through Telegram.

## Quick start

```bash
cp .env.example .env
chmod 600 .env
# edit .env: SAMAD_USERNAME, SAMAD_PASSWORD, PUSHMORE_WEBHOOK_URL
```

Browser deployment (headless Selenium, automatic scheduler):

```bash
docker compose -f docker-compose.browser.yml up -d
```

API deployment (no browser, automatic scheduler):

```bash
docker compose -f docker-compose.api.yml up -d
```

`docker compose up -d` is an alias for the browser deployment, kept for
Phase 1 compatibility.

Inspect state and stop:

```bash
docker compose -f docker-compose.browser.yml ps
docker compose -f docker-compose.browser.yml down
docker compose -f docker-compose.api.yml ps
docker compose -f docker-compose.api.yml down
```

## What it does

1. Authenticate with the credentials from the environment.
2. Select the configured reservation location.
3. Open the upcoming Persian week.
4. Poll until the week's schedule is published.
5. Group meals by day and meal type; choose one lunch and one dinner per day.
6. Submit each reservation exactly once, then verify it through the portal.
7. Send Telegram messages for startup, shutdown, schedule availability, booking
   start, per-run results, skips, and errors.

The scheduler runs on **Tuesday and Wednesday** by default. A confirmed Tuesday
run writes a persistent completion flag for the current ISO week, so Wednesday
is skipped for that week. A failed Tuesday leaves the week incomplete, so
Wednesday retries. The flag changes automatically when the ISO week changes,
including across year boundaries.

## Configuration

All user-specific, environment-dependent, and configurable values come from
environment variables. The central loader is `samad_common/config.py`; a local
`.env` file is read for convenience but never overrides real environment values.

Required:

| Variable | Purpose |
| --- | --- |
| `SAMAD_USERNAME` | Student number / portal username |
| `SAMAD_PASSWORD` | Portal password |
| `PUSHMORE_WEBHOOK_URL` | Pushmore Telegram webhook URL |

Portal and restaurant:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SAMAD_BASE_URL` | `https://samad.app` | Browser web application origin |
| `SAMAD_RESERVE_PATH` | `/food/reserve` | Browser reservation route |
| `SAMAD_API_BASE` | `https://stu.iust.ac.ir` | REST API origin |
| `RESTAURANT_NAME` | Viona free restaurant | Reservation location name |
| `SAMAD_LOCATION` | — | Backwards-compatible alias for `RESTAURANT_NAME` |
| `RESTAURANT_ID` | unset | Optional numeric location id for the API version |
| `SAMAD_UNIVERSITY_LABEL` | `دانشگاه علم و صنعت ایران` | University option selected in the browser |
| `SAMAD_UNIVERSITY_SEARCH` | `علم و صنعت` | Search text typed in the university picker |

Scheduling:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SAMAD_RUN_DAYS` | `tue,wed` | Weekdays (`0`=Monday … `6`=Sunday) |
| `SAMAD_RUN_TIME` | `08:00` | Local execution time (`HH:MM`) |
| `SAMAD_TIMEZONE` | `Asia/Tehran` | Scheduler and message timezone |
| `SAMAD_IMPLEMENTATION` | `api` | `api` or `browser` for the scheduler |
| `SAMAD_MAX_ATTEMPTS_PER_DAY` | `2` | Retry limit per scheduled day |
| `SAMAD_RETRY_MINUTES` | `30` | Delay between same-day retries |

Booking behavior:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SAMAD_TARGET_WEEK` | `upcoming` | `upcoming` or `current` |
| `SAMAD_DRY_RUN` | `0` | `1` = choose targets but reserve nothing |
| `SAMAD_RESERVE_MODE` | `auto` | `auto`, `new`, or `legacy` |
| `SAMAD_POLL_INTERVAL` | `60` | Schedule polling interval (seconds) |
| `SAMAD_MAX_WAIT_MINUTES` | `720` | Maximum wait for the schedule |
| `SAMAD_MAX_CONSECUTIVE_FAILURES` | `15` | Stop polling after repeated API/browser failures |
| `SAMAD_RESERVE_DELAY` | `1.0` | Delay between individual reservations |
| `SAMAD_RESERVE_TIMEOUT` | `30` | Per-request / verification timeout |

Runtime and browser:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SAMAD_STATE_DIR` | `./data` | Persistent state directory |
| `SAMAD_STATE_FILE` | `<state_dir>/state.json` | Weekly completion state |
| `SAMAD_LOCK_FILE` | `<state_dir>/run.lock` | Cross-process run lock |
| `PUSHMORE_TIMEOUT` | `12` | Webhook HTTP timeout (seconds) |
| `SAMAD_BROWSER` | `auto` | `auto`, `chrome`, `chromium`, or `firefox` |
| `HEADLESS` | `1` | Docker images force `1`; local debugging may use `0` |
| `SAMAD_NO_SANDBOX` | unset | Adds Chrome `--no-sandbox` when true/root |
| `SAMAD_SKIP_SELENIUM_MANAGER` | `0` (Docker: `1`) | Use the distro WebDriver instead of downloading one |
| `SAMAD_BASE_IMAGE` | `python:3.11-slim-bookworm` | Docker build base image override |

The complete list is in `.env.example`. Internal algorithm constants (status
names, DOM selectors, polling sub-timeouts, OAuth mobile client id) stay in code.

At startup, the entry points validate credentials, webhook URL, portal URLs,
reservation mode, target week, implementation, and run days. Invalid
configuration is reported through Telegram and the process exits non-zero.

## Telegram webhook

`PUSHMORE_WEBHOOK_URL` is the only outbound communication channel. Notifications
cover:

- application startup and termination,
- schedule availability and chosen booking targets,
- booking start and final per-meal results,
- skips, retries, attempt exhaustion, weekly completion,
- configuration errors, authentication failures, booking errors, and exceptions.

The sender posts the message as `text/plain` first, then retries with form and
JSON bodies for webhook deployments that require them. Every request has a
timeout, all delivery errors are swallowed, and a failure can never interrupt a
booking. Credentials, usernames, bearer tokens, and access/refresh tokens are
redacted before sending.

Create the webhook with [@pushmorebot](https://t.me/pushmorebot), start it, and
copy the unique URL into `.env`. Without it, startup validation fails.

## Docker deployment

The browser image installs Debian Chromium, its matching driver, fonts, `tini`,
and `gosu`. It runs headless as an unprivileged user, needs no WebDriver
download, and writes only to `/data`.

The API image has no browser, Selenium, Playwright, or Chromium dependency.

Both Compose files:

- use a named volume for `/data`,
- run the scheduler with `restart: unless-stopped`,
- provide a one-shot `manual` profile service,
- disable container stdout/stderr via `logging.driver: none`,
- allow 30 seconds for graceful SIGTERM shutdown.

Manual one-shot commands:

```bash
# Browser
docker compose -f docker-compose.browser.yml --profile manual run --rm samad-browser

# API
docker compose -f docker-compose.api.yml --profile manual run --rm samad-api
```

If Docker Hub is blocked, override the base image:

```bash
SAMAD_BASE_IMAGE=registry.docker.ir/library/python:3.11-slim-bookworm \
  docker compose -f docker-compose.browser.yml build
```

## Persistent storage and state

State is stored in `data/state.json` locally and `/data/state.json` in Docker.
The Docker named volumes are `samad-browser-data` and `samad-api-data`. Both the
scheduler and the manual service share the same volume, so state and the run
lock survive container and host restarts.

The JSON document is versioned, written atomically (`fsync` + `os.replace`), and
created with mode `0600`. It keeps a flag per ISO year/week:

```json
{
  "version": 1,
  "weeks": {
    "2026-W49": {
      "complete": true,
      "completed_at": "2026-12-08 09:12:00 +0330",
      "target_week": "2026-12-12 .. 2026-12-18",
      "last_result": "ALREADY_RESERVED=2,SUCCESS=8",
      "attempts": { "2026-12-08": 1 }
    }
  }
}
```

Only confirmed success marks a week complete. Dry runs, missing schedules, and
`FAILED`/`UNCERTAIN` results leave the week incomplete so Wednesday can retry.
Old weeks are pruned after 16 entries.

Duplicate protection has two layers:

1. A non-blocking `fcntl` lock (`/data/run.lock`) around every booking cycle.
   A second scheduler, cron job, or manual run cannot execute concurrently.
2. Before reserving, the portal's own `userWeekReserves` (API) or reserved-card
   state (browser) is read. An uncertain previous attempt is therefore verified
   against the server before any new submission; already-reserved meals are
   reported as `ALREADY_RESERVED` and never submitted twice.

A timeout or connection failure during submission is classified as `UNCERTAIN`
unless a follow-up `userWeekReserves` read confirms the reservation. It is never
retried or resubmitted within the same meal loop, because the server may have
processed the original request. A definite HTTP rejection is `FAILED`; only the
legacy-compatible statuses `400`, `404`, and `405` trigger the PUT fallback.

## Scheduling behavior

The scheduler is a long-running Docker-friendly loop; no host cron daemon is
required. It can also be driven by cron/systemd using one-shot mode.

- **Tuesday:** run the normal workflow, verify the result. On confirmed success,
  persist the weekly flag and notify. On failure or uncertainty, leave the week
  incomplete and notify.
- **Wednesday:** read the current ISO week's flag. If Tuesday succeeded, skip
  and notify. Otherwise retry the normal workflow.
- Same-day retries happen after `SAMAD_RETRY_MINUTES`, up to
  `SAMAD_MAX_ATTEMPTS_PER_DAY`.
- The default execution time is `08:00` in `SAMAD_TIMEZONE`, matching the
  original early-morning workflow. It is configurable with `SAMAD_RUN_TIME`.
- A lock-busy run is reported and does not book.
- SIGTERM/SIGINT trigger a shutdown notification and a clean exit.

Manual and cron entry points:

```bash
python scheduler_main.py                         # long-running loop
python scheduler_main.py --once                  # one forced cycle
python scheduler_main.py --implementation browser
python scheduler_main.py --implementation api --once
```

Example cron line:

```cron
0 8 * * 2,3 cd /opt/samad-bot && ./run.sh scheduler-browser
```

The scheduler itself still enforces the ISO-week flag, retries, and the lock, so
a cron entry that fires on both days is safe.

## Implementation selection

Use the API version when the portal's REST API is reachable and reliable; it has
a smaller image and no DOM dependency. Use the browser version as the fallback
when the API is unavailable or the portal changes its private mobile client.

They are fully independent:

- browser image contains `bot.py`, `browser_setup.py`, `main.py`;
- API image contains `api_bot.py`, `api_main.py`;
- both share only `samad_common` (config, Telegram, state, scheduler) and
  `requirements.txt` / `requirements-api.txt` remain separate.

`SAMAD_IMPLEMENTATION` selects the engine for a single scheduler; the Docker
Compose files pin their own engine explicitly.

## API investigation and limitations

The portal is an SPA that loads university configuration from
`https://api-v2.samad.app/config/universities.json` and then calls the
university host (`https://stu.iust.ac.ir` for IUST). The relevant requests were
identified from the production JavaScript bundle, not guessed:

- `POST /oauth/token` — OAuth2 password grant with the portal's public mobile
  Basic client and `grantType=password`
- `GET /rest/reservations/selfs` — reservation locations (`id`, `name`)
- `GET /rest/reservations/programs/v2?selfId=…&weekStartDate=YYYY-MM-DD+00:00:00`
  — week programs and `userWeekReserves`
- `POST /rest/reserves` with `{programId, app: "MOBILE_APP", count: 1}` — new
  reservation endpoint
- `PUT /rest/reserves/{programId}/reserve` with food/meal/count fields — legacy
  fallback used by older deployments

Authentication, location lookup, program retrieval, and response parsing were
verified read-only against the live portal with the configured account. The
new-reservation POST was **not** executed during verification because the task
forbids real bookings without explicit authorization. The API implementation
therefore retains the legacy PUT fallback and verifies every submission by
re-reading `userWeekReserves`; a booking counts only when the server confirms
the `programId`, `selfId`, and `selectedCount`.

Limitations:

- This is a private mobile API. A server-side change, new captcha requirement,
  or role change can break it.
- The browser version depends on the portal DOM and Ant Design class names, so a
  site redesign can break selectors.
- The target week follows the Persian Saturday–Friday week. `upcoming` mirrors
  the original next-week workflow.
- `RESTAURANT_ID` bypasses name matching for the API; the browser still needs a
  visible location name.
- The scheduler uses a POSIX file lock. Local volumes work; network filesystems
  must support `flock` for strict concurrency guarantees.

## Results and statuses

| Status | Meaning |
| --- | --- |
| `SUCCESS` | New reservation confirmed by the portal |
| `ALREADY_RESERVED` | The meal was already reserved |
| `UNAVAILABLE` | No reservable food for that day/meal |
| `FAILED` | The portal definitely rejected the request |
| `UNCERTAIN` | The request outcome could not be verified (e.g. timeout/connection failure); not retried automatically |
| `PLANNED` | Dry-run only: would have been reserved |
| `ALTERNATIVE` | Another food for the same day/meal; intentionally untouched |

A week is complete only when the run is not a dry run, the schedule was found,
at least one reservation is confirmed or already present, and there are no
`FAILED`/`UNCERTAIN` results. `UNAVAILABLE` meals do not block completion because
the portal may legitimately publish no food for a meal.

## Security

- `.env` and `.env.*` are ignored by Git and Docker; only `.env.example` is kept.
- Credentials are read from the environment and never written to state,
  notifications, or source.
- Telegram text is redacted before sending.
- State is written atomically with mode `0600`.
- Containers run as the unprivileged `app` user after fixing volume ownership.
- Production images contain no test files, mocks, test runners, or dev
  dependencies.

## Local execution

```bash
./run.sh                 # browser, one run
./run.sh api             # API, one run
./run.sh scheduler       # long-running API scheduler
./run.sh scheduler-browser
```

Without `run.sh`:

```bash
source .venv/bin/activate
set -a; . ./.env; set +a

python main.py
python api_main.py
python scheduler_main.py
python scheduler_main.py --once
```

## Verification status

- Configuration loading/validation, state persistence, ISO-week rules, retry and
  skip behavior, lock contention, notification redaction/failure isolation, API
  parsing, and browser parsing were exercised with controlled mocks.
- The API login, location list, and program read endpoints were verified against
  the live portal read-only.
- No real reservation was created during verification.
- Compose files validate with `docker compose config`.
- Docker image build/run requires a working Docker daemon on the deployment
  host. Build both images and run one `SAMAD_DRY_RUN=1` cycle before enabling
  live scheduling.
