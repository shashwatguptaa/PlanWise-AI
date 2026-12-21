# PlanWise single-host deployment

This is a private, single-host deployment for a small installation. It runs the API, a solo Celery worker, one Beat scheduler, Redis and optionally one Telegram consumer. Alembic upgrades a persistent SQLite volume before application services start. Keep the database on a local disk. Multi-host replicas require a shared database and separate load testing.

## Start a fresh instance

Use Docker with Linux containers, recent Compose v2 (2.30+ for raw env files) or v5, and Python 3.12. From the repository root run

```sh
python -m deploy.start
```

The first run creates a private `.env.production` with a random key unless one already exists. It does not copy the developer database, integrations or tokens. It builds a shared application image, starts services and waits for the end-to-end queue heartbeat. The image includes OCR, PDF processing and OR-Tools, so the first build downloads large packages.

- API base URL is http://127.0.0.1:8012. Swagger remains available on the separate development server at http://127.0.0.1:8011/docs.
- Run `python deploy/check.py` again to verify liveness, the database, background jobs and access controls.
- Use `docker compose --env-file .env.production -f compose.deploy.yml ps -a` for status. The migrate container should exit with code 0. Check service logs locally. Avoid publishing full logs or resolved Compose configuration.
- To stop without deleting data run `docker compose --env-file .env.production -f compose.deploy.yml --profile telegram down`. Do not add the volumes flag.
- Set PLANWISE_PORT in the host shell for an alternate loopback port. Keep the compose project name stable across upgrades. Use a unique project name and port for staging.

## Integrations and secrets

Use raw KEY=value lines without shell quoting. Keep the file off Git and outside the build context, with restricted access on the host. The deployment key signs tokens and protects stored Google credentials. Back it up separately and securely. Replacing it invalidates existing sessions and may require reconnecting Google.

* Groq uses GROQ_API_KEY. Leave it empty for offline chat.
* Google needs GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and GOOGLE_REDIRECT_URI, an exact registered HTTPS callback ending in /integrations/google/callback.
* For Telegram set TELEGRAM_TOKEN and TELEGRAM_USERNAME without @. Use a separate staging bot. Before moving a live token, stop its old poller. Start the deployment with `python -m deploy.start --telegram` and link the account. Never run two pollers against one token. To disable an existing poller, explicitly stop the telegram service.
* Add SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD and MAIL_FROM for verification and password resets. WhatsApp remains optional. Use the existing Phase 8 guide for its variables.
* Recreate services after changing environment values. If importing user data, first review pending messages, callback URLs, provider keys, the original SECRET_KEY and which scheduler will deliver jobs. Avoid running both DB copies with active integrations.

## Back up before upgrading

From the project root run the following with a unique filename each time. Create the backups folder on your host first.

```sh
docker compose --env-file .env.production -f compose.deploy.yml exec -T api python -m deploy.backup /data/pre-upgrade.db
docker compose --env-file .env.production -f compose.deploy.yml cp api:/data/pre-upgrade.db backups/pre-upgrade.db
```

The helper uses SQLite online backup, checks integrity and foreign keys and refuses to overwrite a file. Keep encrypted off-host copies on a schedule. Monitor disk usage and retire old snapshots according to your retention policy. Redis queue and Beat state live in separate volumes. Recoveries should start with fresh queues and a review of pending notifications.

To restore, use a **new** Compose project and empty database volume. With the original key and matching release, mount the host backups directory read-only and copy the verified file before starting any services. Example on a Linux host

```sh
docker compose --env-file .env.production -f compose.deploy.yml -p planwise-restore run --rm --no-deps -v "$PWD/backups:/restore:ro" migrate python -m deploy.backup /data/planwise.db --source /restore/pre-upgrade.db
```

Use that same project name for subsequent commands. Review integrations before starting the restored worker. Verify records before switching traffic. For upgrades, stop writers, retain the previous image and database snapshot, build the new release and start it. Roll back schema changes by restoring the matching snapshot and image together.

## Before public traffic

Choose a host and domain, configure DNS and TLS, and keep API port 8012 loopback-only. Redis has no published port. The sample in deploy/planwise.nginx.example is for a host reverse proxy. Supply your own hostname and certificates, validate the configuration and restrict access to intended users. Registration is open to anyone who can reach the API. Configure authentication rate limits, upload limits and log redaction at the edge. Check SMTP and OAuth end-to-end. Do not expose the service directly without these controls.

Monitor /live for process liveness, /health for database access and /ready for the worker and Beat heartbeat as well. A missing heartbeat returns 503 while the API can still serve requests. Investigate prolonged failures before restarting. Health checks do not guarantee external provider delivery. The GitHub Actions workflow runs tests and starts a throwaway deployment on pushes and pull requests. It never publishes an image or deploys to a server.

## AI guardrails

The assistant handles planning requests. Model output is parsed against a closed schema. It cannot call providers, issue approvals or access the database directly. Task updates and deletion previews require a target in the user's own message. Use an explicit ID such as task #12. The server checks the authenticated owner and existing preview, and a changed task requires a fresh review. For deletion, use confirm after reviewing the exact target. Yes and approve are insufficient.

Common credential formats and override instructions in messages, attachment names and extracted text are rejected before saving the chat turn or sending text to Groq. The same outbound text check also covers documents remembered before this update. Provider replies are checked for unsafe links, confirmation instructions, unexpected fields and size limits. These checks are heuristic and may miss disguised text or reject legitimate examples. Review every draft, especially OCR results. Never paste secrets. Voice transcription requires opt-in and uploads the original audio to Groq before its transcript can be inspected.

Production defaults to 12 Groq requests per account per 60-second window. Change AI_CALLS_PER_MINUTE in .env.production to tune this value. The Redis counter is shared across API and Telegram. Each provider request counts separately, including document extraction and transcription. Provider calls fail closed when Redis is unavailable. Local text planning can still work. For public use, also enforce a provider budget and control registration. This quota alone cannot limit multiple accounts.
