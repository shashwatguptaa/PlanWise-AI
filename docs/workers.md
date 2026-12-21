# Phase 8  |  Schedule repair and reminder delivery

## Run locally on Windows

Open Docker Desktop and wait for the Linux engine to be ready. In PowerShell from this project folder, run the following commands after installation or a reboot. Skip the last command when the API is already running.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\Start-PlanWiseWorkers.ps1
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8011 --no-access-log
```

Run one Beat instance. The script checks its PID files, starts a local Redis container with Docker Compose and launches worker and Beat in hidden windows. Use the -Restart switch after changing the worker code or .env, when no jobs are running. It stops the two matching processes and starts fresh ones. Restart the API separately after configuration changes. This single-process Windows worker is intended for development. Keep the machine awake with Docker and the processes running for delivery. Do not expose Redis to the internet.

## What happens in the background

1. FastAPI records an approved reminder in the application database. It has an owner, an exact due time, a status and a duplicate check. Schedule approval alone never queues a message.
2. Celery Beat is an alarm clock. Every 15 seconds it enqueues a check for due reminders. Every five minutes it enqueues a check for opted-in schedule monitors.
3. Redis listens on 127.0.0.1 port 6381. It stores short job messages, such as the name of a function and a notice ID. The saved schedules and reminder text remain in the main database.
4. The Celery worker consumes the jobs. For a due reminder it claims the row once, checks the recipient, title, session and time again, then calls Meta. For monitoring it compares the next seven days against availability, tasks and any connected Calendar. It can prepare a draft. It cannot confirm the draft.
5. GET /workers/status shows Redis connectivity and whether Beat and the worker processed a recent tick. A fresh installation may take about 30 seconds. Check phase8-worker.log and phase8-beat.log if the heartbeat goes stale. The heartbeat does not guarantee WhatsApp delivery.

Sign in at http://127.0.0.1:8011/docs. Use PUT /workers/monitor?enabled=true for read-only Calendar checks and suggested revisions for your account. Use false to disable and clear the findings. GET /workers/status includes conflicts, changes between recent scans, deadline capacity, and a draft_id when a repair was generated. Say "review revision #3" in chat to inspect it. Expired sessions require user input. No device monitoring runs.

## Test schedule repair

Book two future sessions, for example tomorrow at 11 AM and 4 PM. Send "I am unavailable tomorrow from 11 AM to 3 PM. Adjust my schedule" to POST /chat/message. The draft lists local before and after times. Reply using the same conversation_id.

- "reject" discards the preview.
- "confirm revision" saves the revised sessions and the temporary exception locally. Approval reruns constraints and fails if the schedule became stale.
- "publish revision" explicitly updates changed Google events or creates links for new sessions. Review failed rows and retry when safe. Calendar edits use the original IDs and version checks. A batch can partially succeed.
- "WhatsApp only" previews reminders for the changed sessions. It never removes previously published Calendar events. You can also choose this after "confirm schedule".
- "undo last revision" previews a restoration. Confirm separately. Only booking changes and the associated availability exception are restored. Reported work, deadlines and missed-session records remain. Started or locked sessions cannot be restored. Remove linked copies of added sessions explicitly before undo. Publish restored moves separately.

Other examples include "reschedule task #4 with 90 minutes left", "reschedule task #4 due tomorrow 6 PM", "missed session #8", "bring forward my schedule", "show deadline risks", "show schedule history" and "compare revision #3". Use PATCH /sessions/{key}/lock?locked=true for commitments that must not move. Set false to release a lock. A task marked inflexible stays fixed.

POST /reschedule/preview accepts a JSON body. All settings are optional. Use real task IDs.

```json
{
  "days": 7,
  "reason": "Urgent assignment and a lab conflict",
  "task_ids": [4],
  "remaining": {"4": 90},
  "exclude_days": [6],
  "unavailable": {
    "start": "2031-01-07T11:00:00+05:30",
    "end": "2031-01-07T15:00:00+05:30",
    "label": "Lab"
  }
}
```

Existing flexible sessions and unbooked minutes for selected tasks and their prerequisites are considered. Set advance to true to prioritize earlier placements. Day numbers run Monday 0 through Sunday 6. Use up to 30 days and 150 sessions. If no complete feasible repair is found the API returns 409. Existing sessions preserve their lengths. If remaining time is shorter than already reserved work, review those bookings first. Deadline ratios compare known work against available capacity before new breaks. They are not probabilities.

GET /schedules/conflicts and GET /schedules/risks check the requested window. POST /calendar/reconcile compares linked events. Use POST /calendar/sync?session_id=... only after review. It imports external moves or cancels a local session if its linked event disappeared. Recurring events are read as busy occurrences. Only linked work sessions can be patched through revision publishing.

## WhatsApp only

You can test previews without a Meta account. For example, send "Remind me to take medicine tomorrow at 5 PM via WhatsApp only 15 minutes before". No message is sent on preview. For an uploaded timetable choose WhatsApp only when requesting the reminders, supply the semester dates and review the individual future messages. These alerts do not reserve Calendar time. Multiple scheduled messages may incur separate charges.

For real delivery configure a WhatsApp Business Platform sender, a valid access token with messaging permission and an approved text template with two positional body variables. For example, "Reminder for {{1}} at {{2}}." Use the exact approved language code. Only map a verified and consenting phone number to its corresponding authenticated PlanWise user ID. Use GET /user/me to check that ID. The recipient mapping is maintained by the server operator. Never commit credentials or put them in chat.

```dotenv
REDIS_URL=redis://127.0.0.1:6381/0
WA_TOKEN=
WA_PHONE_ID=
WA_VERSION=
WA_TEMPLATE=
WA_LANGUAGE=en_US
WA_RECIPIENTS={"1":"15555550123"}
```

Replace the sample mapping with the actual user ID and international digits. WA_PHONE_ID is Meta's sender phone number ID. WA_VERSION is a supported Graph API version in vNN.0 format. Restart workers and API. GET /workers/status reports configuration presence and the recipient suffix. It cannot validate a token without a provider request.

Review the suffix, title, times and number of alerts. Reply "confirm WhatsApp" to authorize. You can change a lead using "5 minutes before" or "at start". The direct POST /notifications/whatsapp alternative accepts session_ids, optional minutes_before and consent (false by default). Use true only after reviewing those sessions. GET /notifications/whatsapp lists statuses. DELETE /notifications/whatsapp/{key} cancels a pending reminder. Schedule moves invalidate old notifications. Preview and approve replacement reminders for the new times.

Accepted means Meta accepted the request. Delivery receipts and inbound WhatsApp replies are outside this phase. The worker skips stale or changed bookings and suppresses late alerts after the grace period. Rate limits have bounded retries. A timeout leaves an unknown result. Check provider logs before retrying an uncertain send. A worker crash during a send may leave a sending record requiring review.

[Meta template request](https://www.postman.com/meta/whatsapp-business-platform/request/o65u5m5/send-message-template-text) · [Pricing](https://business.whatsapp.com/products/platform-pricing) · [Messaging policy](https://business.whatsapp.com/policy) · [Celery with Redis](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)
