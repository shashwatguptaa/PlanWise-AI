# PlanWise AI

**Private beta · v0.9.1-beta** · Python 3.12 · FastAPI · Google OR-Tools · Celery

Turn a deadline, a syllabus or a list of tasks into a schedule you can review. PlanWise splits work around existing commitments, tracks time and proposes a revised plan when a session slips.

> **Example request**
>
> I want to learn FastAPI in 15 days. Include authentication, databases, testing, Docker and a final project.

Review the milestones, choose your session length and approve a local schedule. Publishing to Google Calendar or requesting Telegram reminders takes a separate decision.

## Try it locally

Use Python 3.12 in a fresh checkout. The core API works without cloud keys, Redis or a running bot.

```sh
python -m venv .venv
# Linux or macOS
source .venv/bin/activate
# Windows PowerShell users can activate with .\.venv\Scripts\Activate.ps1 instead
python -m pip install -r requirements-dev.txt
python -c "import secrets,pathlib; pathlib.Path('.env').open('x').write('DB_CONNECTION=sqlite:///./planwise.db\nSECRET_KEY='+secrets.token_urlsafe(48)+'\n')"
python -m alembic upgrade head
python -m uvicorn main:app --host 127.0.0.1 --port 8011 --no-access-log
```

Open [Swagger](http://127.0.0.1:8011/docs). Register via `POST /user/register`, log in via `POST /user/login`, then paste the returned token into **Authorize**. Try `POST /chat/message` with this body.

```json
{"message":"Add task revise SQL joins for 45 minutes","mode":"offline"}
```

Review the preview. Send a second request with the returned `conversation_id` and the message `confirm`. Then ask `Plan my day`. See the [API walkthrough](docs/api.md) for dependencies, sessions and calendar setup.

## How it works

```mermaid
flowchart LR
    U[API client] --> API[FastAPI]
    T[Telegram] --> P[Private chat poller]
    P --> A[Assistant]
    API --> A
    A --> I[Local parser or Groq]
    I --> V[Validated intent]
    V --> S[CP-SAT or greedy scheduler]
    S --> D[Draft]
    D -->|User approval| DB[(SQLite)]
    DB -->|Separate approval| G[Google Calendar]
    B[Celery Beat] --> R[(Redis)] --> W[Celery worker]
    W --> DB
    W -->|Opt-in reminders| T
```

**Scheduling.** The solver accounts for booked sessions, deadlines, prerequisites, breaks and daily limits. It prioritizes weighted work and preferred focus windows. A greedy fallback covers large problems or a constrained search. Tasks that cannot fit appear in the draft with reasons. The [scheduler guide](docs/api.md#how-the-scheduler-decides) explains the tradeoffs.

**Data.** Each user owns tasks, preferences, conversations and integration links. Milestones connect goals to tasks. Dependencies order tasks. Work sessions keep booking snapshots, timer events and feedback. Alembic manages the schema. The [analytics guide](docs/analytics.md) explains time attribution, incomplete history and CSV export.

**AI and permissions.** Groq is optional. The assistant validates structured responses and checks action targets against the request. Server-side ownership checks and confirmation rules govern writes. Input filters can miss disguised instructions, so inspect every preview. Production limits model calls per account. Unapproved accounts have four assistant requests across API and Telegram, with basic commands and pending confirmations available separately. See [approval codes](docs/telegram.md#owner-approval-and-the-assistant-trial).

## Telegram and reports

Use `/home` to find the next session, `/focus` to manage its timer and `/stats` to explore progress. Weekly totals come from timer intervals and manual entries. This is the actual chart renderer with synthetic study sessions.

![Sample Telegram weekly report showing 9h 40m over six active days](docs/weekly-focus.png)

## Deployment and testing

| Goal | Guide |
|---|---|
| Start a private single-host stack | [Docker Compose, backup and recovery](docs/deployment.md) |
| Configure Redis and periodic work | [Workers and schedule revisions](docs/workers.md) |
| Connect a private chat | [Telegram setup and commands](docs/telegram.md) |
| Configure optional providers | [Environment template](.env.example) |

With Docker running, `python -m deploy.start` starts an isolated instance on loopback port 8012. Production hides Swagger. Use `python deploy/check.py` to verify readiness. Enable the Telegram profile only after stopping any existing poller for that token.

```sh
python -m pip check
ruff check src tests migration main.py deploy
python -m pytest -q
```

The local beta suite covers 108 tests, including migration upgrades, cross-account isolation, scheduling conflicts, approvals, reports and backup recovery. [GitHub Actions](.github/workflows/deployment.yml) runs tests and a disposable Docker startup check on main and pull requests. It does not deploy to Azure.

## Beta scope and roadmap

The current target is a small, single-host installation. Before broader access, validate Azure costs, HTTPS, backups, registration controls and concurrent load. A web dashboard and personalized duration models are planned. Current recommendations use historical statistics. No model training is required.
