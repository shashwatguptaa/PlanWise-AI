# PlanWise AI API

The API covers accounts, tasks, availability, work sessions and optional Google Calendar sync. Python 3.12, FastAPI, SQLAlchemy and Alembic. Local development uses SQLite. No Redis, Celery, paid API key or mail server is required for the core workflow.

## Run the current workspace

From PowerShell in the project root, run these commands.

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8011 --no-access-log
```

Open [Swagger](http://127.0.0.1:8011/docs) or [health](http://127.0.0.1:8011/health). Press Ctrl+C in that terminal to stop the server.

## First setup on another machine

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -c "import secrets,pathlib; pathlib.Path('.env').open('x').write('DB_CONNECTION=sqlite:///./planwise.db\nSECRET_KEY='+secrets.token_urlsafe(48)+'\n')"
```

Then run the workspace commands above. The setup creates a private key once. Keep .env and database files out of Git. See [.env.example](../.env.example) for optional settings.

## Try the API in Swagger

1. Open POST /user/register and select Try it out. Replace the example body with the following JSON and execute it. Use a unique password for your real account.

```json
{"name":"Demo","username":"demo","email":"demo@example.org","password":"example-only-742"}
```

2. Execute POST /user/login with the same username and password. Copy the value of token without quotes into Authorize. Swagger adds Bearer automatically.
3. Execute POST /tasks with this body. Replace the generated example instead of sending null for every optional field.

```json
{
  "title": "Revise SQL joins",
  "priority": "high",
  "category": "study",
  "due_date": "2027-01-15T18:00:00+05:30",
  "estimated_duration": 90,
  "minimum_session_duration": 30
}
```

4. Use the returned id with PATCH /tasks/{task_id}. Send `{"status":"in_progress","actual_duration":30}`. The remaining estimate should be 60 minutes.
5. Add a second task. Use PUT /tasks/{task_id}/dependencies/{requires_id} with the second ID first and the SQL ID second. Completing the second task should return 409 until the SQL task is complete.
6. Use POST /tasks/{task_id}/complete and GET /tasks/{task_id}/history to confirm the result.

## API conventions

- Times use an explicit UTC offset on input and UTC in storage. Durations are whole minutes. Actual duration is cumulative. A supplied remaining duration overrides the estimate for that update. A progress percentage takes precedence over elapsed minutes when recalculating.
- GET /tasks supports q, priority, status, category, overdue, sort, offset and limit. Sort by newest, deadline or priority. Set overdue=true for unfinished past deadlines.
- Create a subtask by supplying parent_task_id. Parent tasks require all subtasks to finish. Deleting a parent detaches its children. Deleting a task removes its dependency links and history.
- PATCH /tasks/bulk accepts `{"ids":[1,2],"changes":{"priority":"urgent"}}` and commits all changes together.
- Recurrence accepts daily, weekly or monthly with a deadline. Completion creates one new standalone task based on the prior deadline in UTC. It does not copy subtasks or dependencies. Set recurrence to null to stop future repeats.
- The original /tasks/create, /tasks/all_tasks, /tasks/get_task/{task_id}, /tasks/update_task/{task_id}, /tasks/delete_task/{task_id} and /user/is_auth paths remain available. Sign in again after upgrading.
- POST /user/refresh expects the refresh token in the token field and rotates it. Access tokens default to 30 minutes and refresh tokens to 14 days. Logout signs out every device. DELETE /user/me requires the password and permanently deletes the account and its tasks.
- Email verification is optional locally. Configure SMTP_HOST and MAIL_FROM plus credentials if needed for STARTTLS delivery. Verification and recovery use single-use codes valid for 30 minutes. Without SMTP, send-verification and forgot-password return 503. Delivery uses in-process background tasks without persistent retries.

## Database and tests

Alembic owns schema changes. Startup never creates tables. For MySQL use a URL like `mysql+pymysql://localhost/planwise?charset=utf8mb4` with URL-encoded credentials. Test upgrades on a backup copy first. Existing installations need user_table and user_tasks with a valid cascading ownership foreign key. Review duplicate emails and missing task owners before migration. The migration normalizes email case and backfills completion status. Old completion dates are unknown. Restore a backup to return to a pre-Alembic schema.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\ruff.exe check src tests migration main.py
```

Tests use a temporary SQLite database and mock email delivery. MySQL and real SMTP require separate integration checks. Keep this development server local until public deployment controls such as HTTPS, rate limits and reliable email delivery are configured.

## Phase 2 — Preferences and timed work

Sign in through Swagger, authorize with your access token and create a task. Try POST /sessions/start-now with that task_id and duration 25. This reserves the current minute and starts timing immediately if the slot is free. Keep the returned session id.

1. POST /sessions/{key}/pause with `{"reason":"Phone call"}` to record an interruption.
2. POST /sessions/{key}/resume to keep working. GET /sessions/{key} returns live worked_seconds and the event log.
3. POST /sessions/{key}/complete with `{}` to finish the session. Use `{"remaining_duration":40}` to revise the estimate or `{"task_completed":true}` to finish the task and cancel its other scheduled slots.
4. GET /tasks/{task_id} to check the updated actual_duration and remaining_duration.

The timer runs until paused, finished or cancelled, even after the booked end. Pausing, finishing and cancelling credit elapsed work in whole minutes across sessions. Pauses never count. Task completion and percentage are explicit user judgments. Only one timer can run per account. Sessions use server time, so closing the browser does not stop a timer.

### Set a weekly routine

GET /preferences returns your current settings. PUT /preferences replaces them. Omitted fields revert to defaults. Existing bookings stay unchanged. Monday is 0 and Sunday is 6. Local windows end at 24:00 at the latest. Split overnight commitments at midnight.

```json
{
  "timezone": "Asia/Kolkata",
  "wake": "08:00",
  "sleep": "24:00",
  "working_days": [0,1,2,3,4,5],
  "daily_limit": 360,
  "preferred_session": 50,
  "break_minutes": 10,
  "busy": [
    {"label":"College","days":[0,1,2,3,4],"start":"09:00","end":"16:00"},
    {"label":"Gym","start":"18:00","end":"19:00"},
    {"label":"Exam","date_override":"2031-01-11","start":"09:00","end":"11:00"}
  ],
  "focus": [{"label":"Coding","start":"19:30","end":"21:00"}]
}
```

GET /availability?day=2031-01-06 shows local free windows and the remaining daily booking budget in minutes. Both must fit the reservation. Focus periods are suggestions. Reminder and rescheduling settings are saved for future use. When Google is connected, availability also checks the primary calendar.

### Reserve time in advance

POST /sessions accepts `{"task_id":1,"start":"2031-01-06T16:30:00+05:30","duration":45}`. Substitute your task ID and a future time. Omit duration for the preferred session length. Start within the booked window via POST /sessions/{key}/start. List unstarted expired slots with GET /sessions?overdue=true and manually mark them via POST /sessions/{key}/miss. POST /sessions/{key}/cancel releases a booking. No worker or external service is required.

## Phase 3 — Optional Google Calendar

The local planner works without a Google account. The integration uses the primary calendar only. PlanWise reads events live and syncs individual linked sessions on demand. There is no background sync or notification worker.

### Connect once

1. In [Google Cloud](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com), choose a project and enable Google Calendar API. Configure the OAuth consent screen in Google Auth Platform. For an external project in Testing, add your Google account as a test user. Configure `openid` and `https://www.googleapis.com/auth/calendar.events.owned`. PlanWise compares a hash of the Google subject ID when renewing a Calendar connection.
2. Create a [Web application OAuth client](https://console.cloud.google.com/auth/clients). Register this exact authorized redirect URI, without a trailing slash.

   `http://127.0.0.1:8011/integrations/google/callback`

3. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to your private .env, preserving DB_CONNECTION and SECRET_KEY. See .env.example. Never paste secrets or callback URLs into chat or Git. Keep SECRET_KEY stable because it protects both authentication and encrypted Google tokens.
4. Restart the API using the command above. If running in the background, stop only the PlanWise process identified by its Uvicorn startup log before restarting. Keep access logging off so callback parameters stay out of logs.
5. In [Swagger](http://127.0.0.1:8011/docs), sign in and authorize as usual. Execute POST /integrations/google/connect and open authorization_url in the same browser profile within 10 minutes. Keep the host as 127.0.0.1 throughout. After consent, check GET /integrations/google/status. The callback uses a one-time state, an HttpOnly browser cookie and PKCE.

### Try a calendar round trip

- POST /integrations/google/reconnect starts browser authorization for an existing Calendar connection. Use the same browser and Google account. In Telegram, send /calendar and choose Reconnect Google Calendar. A successful callback updates the existing credentials in place. Cancellation, a mismatched identity or a missing refresh token leaves saved mappings alone. Legacy connections without a stored identity require working credentials and a matching self-organized event owner in the first 250 events on both primary calendars. If proof is unavailable, renewal fails safely. Disconnecting removes local mappings and is separate from renewal.
- GET /calendar/events?day=2031-01-06 lists the primary calendar for the selected local date. GET /availability and new session bookings consult Google automatically while connected. Declined or transparent events do not block time. A Google outage blocks calendar-dependent bookings until recovery or disconnect.
- Create a future scheduled session using POST /sessions. PUT /calendar/sessions/{key} publishes its task title and reserved times. Use the session ID, not the task ID. GET /calendar/links lists saved links. Retry the same PUT after a timeout to reconcile the reserved Google event ID.
- PATCH /calendar/sessions/{key} with `{"start":"2031-01-06T17:00:00+05:30","duration":45}` moves the linked event and updates its title from the task. Substitute a free future time. Stale versions and conflicting moves return 409.
- After moving an event in Google, POST /calendar/sync?session_id=123 imports the new times for that scheduled session. Remote deletion cancels a scheduled session on sync. Timers are never automatically interrupted. Conflicts leave the local booking unchanged. Fix the time in Google and retry.
- DELETE /calendar/sessions/{key} removes the linked event from Google and retains the local session. Local cancellation, completion or deletion alone does not delete remote events. Remove unwanted Google events before deleting their local task or disconnecting.
- DELETE /integrations/google/disconnect removes credentials and links, attempts Google revocation and preserves existing Google events. If revocation is unconfirmed, review [Google account connections](https://myaccount.google.com/connections). Reconnecting does not restore old links.

See Google's [web OAuth guide](https://developers.google.com/identity/protocols/oauth2/web-server), [event listing](https://developers.google.com/workspace/calendar/api/v3/reference/events/list) and [conditional updates](https://developers.google.com/workspace/calendar/api/guides/version-resources). Automated tests mock Google. Validate a real account with a disposable session before relying on sync.

## Phase 4 — Automatic planning

In [Swagger](http://127.0.0.1:8011/docs), authorize and open Scheduling. Try POST /schedules/generate with this body.

```json
{"days": 7, "algorithm": "cp_sat", "preference_choice":"previous"}
```

Omitting start_date begins today in your preference time zone. Omit task_ids for all open tasks, or use a list like [12, 15] to plan specific tasks plus unfinished prerequisites. Use 1–14 days and up to 100 tasks including prerequisites. New blocks start at least five minutes after generation. Times in a proposal include local offsets. Confirmed session endpoints use UTC.

1. Review the proposal id, sessions, already_booked IDs and unscheduled reasons. The preview persists as a draft. It reserves no time. GET /schedules/{key} retrieves that snapshot.
2. POST /schedules/{key}/confirm saves the reviewed blocks together as local sessions. Confirmation rechecks the calendar, availability, current tasks and deadlines. A stale draft returns 409 and creates no sessions. Generate a fresh proposal after changes. Repeating a successful confirmation returns the original result. POST /schedules/{key}/reject discards a draft without changing bookings.
3. GET /schedules/today and GET /schedules/week show local sessions. The week view starts today or at the optional start_date.
4. For Google Calendar, explicitly PUT /calendar/sessions/{key} using a returned session_id. Publishing is separate from approval.

### How the scheduler decides

The planner subtracts existing reservations from remaining work. It leaves booked sessions alone, including fixed appointments. Prerequisites and subtasks must be planned before dependent work. Active or overdue sessions need review. Set a positive remaining duration for tasks without estimates.

The greedy method schedules by deadline and priority. The default CP-SAT method tries balanced blocks around your preferred length, favors more priority-weighted work, and rewards early starts and focus periods. Its search is limited to two seconds and falls back to greedy for large problems, no solution in time or better coverage. Neither method guarantees the best possible plan. Both use the same checks for calendar conflicts, mandatory deadlines, session minimums, breaks and daily limits. Splitting never changes a task's total requested minutes.

A task that cannot be fully allocated is listed instead of silently shortening it. Other tasks can still be approved. The capacity figure excludes existing bookings but does not deduct breaks between new blocks. The minimum shortfall is a lower bound. Even with enough total minutes, fragmented availability or an early deadline may prevent placement.

## Phase 5 — Conversational API

Sign into Swagger and use the Assistant group. POST /chat/message accepts a message plus optional conversation_id and mode. Start with this JSON body.

```json
{"message":"Add revise SQL for 45 minutes due tomorrow high priority","mode":"offline"}
```

Send the following messages one at a time, substituting the ID from the response. Review the draft before confirming.

```json
{"message":"6 PM","conversation_id":1}
```

```json
{"message":"confirm","conversation_id":1}
```

Use cancel to discard a draft. A new command supersedes the pending task change in that conversation. Read or delete local history through GET /chat/conversations and GET or DELETE /chat/conversations/{key}. History stores messages and replies in the local database. Avoid sending credentials. Each thread remembers its pending request, last saved task and goal context.

Offline mode recognizes common patterns such as "List tasks", "Show overdue tasks", "Make task 3 urgent", "Complete task 3", "Delete task 3", "Show my schedule today", "When am I free tomorrow?" and "Plan my week". Planning produces a draft only. Approve with POST /schedules/{key}/confirm after reviewing the proposed sessions.

### Optional Groq model

Create a [Groq API key](https://console.groq.com/keys) and add GROQ_API_KEY to .env. The app reads this on each request. GET /chat/status reports whether a key is present. It cannot verify the key until a model request succeeds.

Auto mode uses Groq when a key is present. Groq mode requires the key. Offline mode always uses local command parsing. Groq receives the current request text, local timestamp and extraction instructions. PlanWise does not append account history or calendar records. Confirmation and cancellation run locally. Calendar-dependent commands still check Google if connected. Review [Groq plan limits](https://console.groq.com/docs/rate-limits) and [structured output support](https://console.groq.com/docs/structured-outputs).

## Phase 6 — Goals, schedule approval and batch publishing

Use POST /chat/message in [Swagger](http://127.0.0.1:8011/docs). Begin with a new conversation.

```json
{"message":"I want to learn FastAPI in 15 days","mode":"groq"}
```

Use the returned conversation_id for each follow-up. For example, if the response ID is 8, send the following body.

```json
{"conversation_id":8,"message":"confirm goal"}
```

| Message | Result |
| --- | --- |
| step 1 60 minutes | Revise the first milestone before approval |
| confirm goal | Review planning preferences before saving the goal and drafting sessions |
| show goal progress | Check completed milestones without losing the pending review |
| confirm schedule | Recheck availability and save local sessions |
| publish | Publish the approved sessions to the connected primary Google calendar |
| cancel | Clear the pending action without undoing saved work |
| review schedule #1 | Load an owned proposal for approval or publication |
| make it urgent | Preview an edit to the recent task or update a pending creation draft |

LangGraph routes each message to controlled backend functions. An explicit approval is required at each stage. Model output cannot trigger publication. Goal previews include one-based prerequisite indices, minutes, completion criteria and a proposed end-of-day deadline in local time. The planning horizon is 1–30 days including today. Longer projects should be divided into shorter goals. Offline goal previews use a generic study template. GET /goals lists saved goals and GET /goals/{key} shows their tasks and progress.

POST /schedules/generate supports interval_minutes of 5 (default) or 15. Use “Plan my week in 15-minute intervals” in chat. Session starts snap forward to the grid. Durations remain exact. The CP-SAT optimizer penalizes heavy days and enforces the selected session maximum and tries to keep shorter tasks together. Deadlines, existing bookings and limited availability can still concentrate work. daily_minutes reports newly proposed minutes per day. Previously generated proposals are unchanged. Generate a fresh proposal for the updated behavior.

For direct API use, POST /schedules/{key}/publish with `{"approved":true}` and the confirmed proposal ID. This is an external write. Inspect results per session. Successful writes remain if another event fails. Retry the same proposal to reconcile timed-out inserts and skip previously linked sessions. Changed or cancelled sessions are reported individually. Publishing does not send invitations. The tests simulate Calendar responses to avoid modifying real calendars.

## Remove published goal events

In POST /chat/message, send `{"message":"Remove calendar events for goal #1"}` with your goal ID. The preview lists confirmed local Google links, including dates and session IDs. It does not query live event details. Use the returned conversation_id for subsequent requests. Reply "cancel" to abandon the preview or "only sessions 2, 4" to narrow it. A date in YYYY-MM-DD format in the original request filters by local start date.

Only "confirm remove N" with the exact preview count requests deletion. The assistant checks ownership, the saved event identity, the Google private marker and the event version. Changed events may need review. Deletion clears the Google events and their associated alerts. Local tasks, sessions and goals stay in PlanWise. After a partial failure, request a new preview to see remaining links.

## Phase 6.5 — Choose preferences for every new schedule

Send `{"message":"Plan my week"}` to POST /chat/message. For a goal, review its milestones and reply confirm goal. Both paths now pause before generating a draft. Keep the returned conversation_id for every follow-up.

1. PlanWise displays saved preferences or initial defaults. Reply **use previous** or **customize**. A generic yes does not choose settings.
2. To customize, send **2 hours with a 15-minute break** or **2 hours, 15 minute breaks, 4 hours daily, focus 18:00-21:00, remind 10 minutes before**. Use 24-hour times. Omitted fields retain their previous values. The reply parser runs locally.
3. Review the resulting settings. Reply **this plan only** or **save**. Saving changes defaults immediately when generation succeeds, even if you later reject the draft. Every new plan asks again. Reply **cancel** before generating to abandon the request.
4. Check the numbered sessions and objectives. **Confirm schedule** saves sessions locally. **Publish** sends titles, objectives, times and one popup reminder per event to Google Calendar. Notification delivery depends on your Calendar and device settings.

Preferred session length is a hard cap for generated plans. Existing bookings and manually entered sessions are separate. Breaks are minimum gaps and daily limits count existing work. Focus windows influence CP-SAT without blocking other available hours. An unsplittable task longer than your chosen maximum remains unplaced. Change the limit or make the task splittable and generate a fresh plan.

New Groq goals include ordered exercises that are distributed over the sessions in each proposal. Offline or older goals use milestone outcomes and progress prompts. The calendar title carries the session number when a task spans multiple blocks. The description contains the objective. Existing events are unchanged.

For direct POST /schedules/generate calls, omitting preference_choice returns the prompt (200). Resubmit the full request with preference_choice set to previous or customize (201 for draft creation). Example for one plan only:

```json
{
  "days": 7,
  "preference_choice": "customize",
  "save_preferences": false,
  "preferences": {
    "preferred_session": 120,
    "break_minutes": 15,
    "daily_limit": 240,
    "focus": [{"label":"Study","start":"18:00","end":"21:00"}],
    "reminder_minutes": 10
  }
}
```

## One-off meeting reminders

POST /chat/message with `{"message":"Give me a reminder to take a meeting at 2pm and remind me before 15min"}`. If needed, reply with the date (today, tomorrow, a weekday or YYYY-MM-DD) using the returned conversation_id. Alternatively, send the complete request, such as "Schedule a team meeting tomorrow at 2 PM for 45 minutes and remind me 1 hour before".

Check the local start, end and remind_at in the preview. Reply "30 minutes before" to change just this alert, "cancel" to discard it, or "confirm reminder" to write the standalone Google Calendar event. Meetings ask for a duration or end time if omitted. Without a lead time, the saved reminder preference applies. This flow uses local parsing and does not change scheduling preferences. Google Calendar must be connected for confirmation. No invitations are sent. Existing conflicting bookings are left alone. Manage the resulting event in Google Calendar or through chat. Device notification settings control delivery.

## Phase 6.6 Calendar and optional checklists

Run `python -m alembic upgrade head` before starting the API. Use the same conversation_id for follow-ups in POST /chat/message. Review the preview before confirming.

- "Remind me to take medicine tomorrow at 5 PM, 2 minutes before" creates a one-minute free event after confirmation.
- "Schedule a meeting tomorrow from 2 PM to 3 PM, 1 hour and 15 minutes before" sets two popups. Use "end at 3:30 PM" or "for 45 minutes" to revise it. Up to five distinct popup times are supported. Study sessions use your preferred length.
- "Rahul's birthday on 25 December" previews a private annual birthday. The default alert is one day before midnight. "Add an all-day reminder to submit report tomorrow" previews a single free Calendar event. Check the preview for alerts already past.
- Send "confirm reminder" or "cancel". GET /calendar/activities lists standalone activities tracked since this upgrade. Use "edit event #1 for 45 minutes" and confirm, or "delete event #1" followed by "confirm delete". Deleting a birthday removes the series. Older entries and externally edited events may require Google Calendar.

### Optional Google Tasks

Only enable the Google Tasks API and add https://www.googleapis.com/auth/tasks to Google Auth Platform Data Access if you want checklist copies. POST /integrations/google/tasks/connect and open authorization_url in the same browser with the intended account. Check GET /integrations/google/tasks/status. DELETE /integrations/google/tasks/disconnect forgets the local Tasks credentials.

"Add buy groceries to Google Tasks tomorrow" or "Copy today's events to Google Tasks" previews date-only items. Send "confirm google tasks" to copy to the default task list. This is a one-time copy of up to 100 items. Calendar stays intact. Keep the PlanWise marker in task notes so repeat copies can skip duplicates. Ordinary tasks stay in PlanWise.

## Phase 7  |  Planning from files

In Swagger, sign in and open POST /chat/upload. Choose a file and fill in the message. Each upload starts a new conversation. Use the returned conversation_id with POST /chat/message for all subsequent messages.

| kind | Example message | Follow-up |
| --- | --- | --- |
| poster | Remind me 15 minutes before this event | Check title, date, local times, venue and popup. Use "rename to Hackathon", "location Hall B", "end at 5 PM", then "confirm reminder". |
| syllabus | Plan this syllabus in 15 days with practice questions and revision | "Remove unit 2", "Give more time to normalization", "Keep Sundays free", "step 1 90 minutes", "confirm goal", "previous" or "customize", "confirm schedule", then "publish". |
| timetable | Add all classes from 2031-01-07 to 2031-04-30, remind me 10 minutes before | "section A", "except 2031-01-20", "edit class 1 Monday 09:00-10:00 DBMS Room 201", "remove class 2", then "confirm timetable". |

Auto detects common layouts. Select kind manually for ambiguous files. Start with "show document" to read the extraction first. Text, including text that looks like commands, is data. Review previews carefully, especially OCR dates, AM/PM, rooms, breaks and blank cells. For uncertain dates use YYYY-MM-DD. All times use the PlanWise profile time zone.

- Local processing is the default. PNG/JPEG and image-only PDF pages use RapidOCR. PDF text, DOCX paragraphs/tables and XLSX cells are read directly. Embedded Office pictures, handwritten text, merged cells and complex layouts may require correction. A single poster targets one event. Use clear times such as 09:00-10:00, weekdays as rows or columns, and explicit room labels.
- Choosing groq explicitly for document interpretation sends extracted text to the configured Groq model. It works on text and row layout, not raw photographs. No new paid provider is required. Local syllabus planning groups numbered units or paragraphs in reading order with adjustable estimates. Groq can suggest subject-specific dependencies and exercises.
- One active file per conversation. The source file is not retained by PlanWise after processing. Extracted text lives in the application database until "forget document" or DELETE /chat/conversations/{key}. Forgetting clears the pending preview. Saved goals, tasks, events and prior message history remain separate. "show syllabus plan" retrieves the saved breakdown. "Extend by 2 days" previews a change to the same goal. "Replan syllabus" schedules remaining work. Existing confirmed bookings remain fixed. Removing an already saved unit marks it complete after approval and requires resolving its open sessions first.
- Timetable previews support up to 60 weekly series over at most 367 days. Check unparsed lines. Choose semester dates, optional section and holidays before confirmation. Conflicts stop the import before insertion. Google can partially accept a batch if a network error occurs. Retrying the same preview checks deterministic IDs and skips existing series. Manage published class series directly in Calendar.
- Limits include 10 MiB per file, 11 MiB multipart request with Content-Length, 60 PDF pages, 16 MP per standalone image, 100,000 extracted characters, 40,000 characters for Groq, two reader workers per process and a 90-second reader timeout. Syllabus plans use the existing 30-day scheduling horizon.

## Phase 8

See the [adaptive scheduling and worker setup guide](workers.md) for Redis, Celery, schedule revisions, optional monitoring and WhatsApp-only delivery.

## Phase 8.5

See [Telegram setup and private account linking](telegram.md) for the hidden token prompt, reminders, controls and opt-in reports.

## Phase 9

See [productivity reports, manual time logging, feedback and CSV export](analytics.md).

## Single-host deployment

See [Deployment, health checks and recovery](deployment.md). Run python -m deploy.start from the project root for an isolated instance on port 8012.

## Phase 10.7 · Portable calendar copies

Chat preview responses may include a top-level `calendar` object with connected, telegram (timed preview supported), ics (private relative path), and google_url (manual editor for a single disconnected event). Do not log editor URLs. They contain calendar details. The server generates them without contacting Google.

Authenticated endpoints return a private, non-cacheable text/calendar attachment. GET /schedules/{key}/calendar.ics exports current scheduled members of an owned confirmed proposal. GET /chat/conversations/{key}/calendar.ics resolves the current exportable preview in that conversation. Recheck the current preview after editing it. Neither endpoint publishes events or queues alerts. Both stay behind the private API boundary.
