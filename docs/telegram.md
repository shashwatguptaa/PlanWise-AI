# Phase 8.5 | Telegram setup

For local development, use a dedicated bot, one PlanWise API process and the existing Celery worker. No public endpoint or tunnel is needed. WhatsApp credentials are optional.

## Telegram onboarding

New users can send /start in private chat. PlanWise creates a Telegram-only
account without an email or password. /access shows the generated username
for approval. Reconnecting the same native identity after /unlink preserves
tasks and trial usage. Existing web users should use their private link first
to avoid creating a separate account. Accounts are never merged by display name.

The configured owner uses the web link below. Both the Telegram ID and PlanWise
username must match. /access opens the approval controls. Give the selected user
their one-time code privately. They redeem it with /verify followed by the code.
Owner approval removes the assistant trial cap only. Provider rate limits remain.

/help groups commands by topic. /settings switches between offline, auto and Groq
chat and can re-enable alerts. /delivery shows five recent reminders. Accepted
means Telegram acknowledged the message. Device notification banners depend
on chat and phone settings. /test queues a Telegram-only reminder after one minute.

## Link an existing web account

1. Open [@BotFather](https://t.me/BotFather) in Telegram. Send /newbot, enter a display name such as PlanWise AI, and choose an available username ending in bot. Keep the token and the link below private.
2. Open PowerShell in the project directory. Run the following command and paste the token at the hidden prompt. Press Enter even if the screen remains blank.

```powershell
.\.venv\Scripts\python.exe -m src.telegram.client
```

The command asks Telegram for the bot identity and checks that no webhook is active. It saves the token locally in the Git-ignored .env.telegram file. This is a plaintext secret. Do not share or commit it. If exposed, revoke the token in BotFather and repeat setup. A running API detects the file within a few seconds.

3. Open [Swagger](http://127.0.0.1:8011/docs). Sign in with POST /user/login. Paste the returned access token in Authorize. Under Telegram, execute POST /integrations/telegram/connect. Open the returned url in your own Telegram account and press Start. The link can be used once, expires in ten minutes and grants access to the account that opens it. Requesting another link invalidates the previous one.
4. GET /integrations/telegram/status should show configured, polling and connected as true. Allow 20 seconds for the first poll. GET /workers/status should show redis and periodic_jobs_running as true. Ignore the WhatsApp field.
5. Send /test to your bot. You should get a quick acknowledgment, then a separate test alert in about 60 to 75 seconds. This test uses the database, Celery Beat, Redis and the worker. It creates no Calendar event. GET /notifications/telegram shows delivery state. A sent state means Telegram accepted the message, not that the device displayed a banner.

## Use the bot

- /help, /today, /week, /settings, /new and /page 2 work in the linked private chat. /week reports the last seven complete local days.
- Try "Remind me to take medicine tomorrow at 5 PM via Telegram 15 minutes before". Check the preview, then send "confirm Telegram". Use "5 minutes before", "at start" or "cancel" before confirming.
- Confirm a local schedule first. Send "Telegram only" followed by "confirm Telegram" in that conversation. For a single session use "Telegram only for session #12". The existing publish command still means Google Calendar. Previously published events are unchanged.
- Use Snooze or Dismiss on a reminder. Session alerts also include Start, Pause, Resume, Finish session and Reschedule. Start is valid during the booked time. Finish session stops a running or paused timer and records work. It does not mark the entire task complete. Reschedule previews a revision marking the old slot unavailable. Use "confirm revision" or "reject". After moving sessions, approve reminders again.
- Use /timer start 12, /timer pause 12, /timer resume 12, /timer complete 12 or /move 12 with the actual session number.
- Attach a photo or a PNG, JPG, PDF, DOCX or XLSX file up to 10 MiB. Caption examples include "Remind me on Telegram 15 minutes before this event", "Cover this syllabus in 15 days with revision" or "Remind me via Telegram 10 minutes before my classes". Every attachment starts a new document conversation. A timetable reminder list does not reserve time on Google Calendar.
- To silence and cancel pending Telegram reminders send /stop. To remove the link and Telegram notification history use /unlink or DELETE /integrations/telegram/disconnect. PlanWise chat history and saved tasks remain. To remove an uploaded document send "forget document" in its conversation before disconnecting.

## Optional preferences

In PUT /integrations/telegram/preferences supply the fields you want to change. Daily and Monday reports use your PlanWise time zone. Disabling reminders cancels pending alerts. Enabling them again does not recreate cancelled notifications.

```json
{
  "reminders": true,
  "daily": true,
  "weekly": true,
  "hour": 8,
  "voice": false,
  "mode": "offline"
}
```

New direct Telegram registrations start in auto mode. Greetings and short events like “interview tmrw” run locally. Complex text requests may use Groq when configured. Auto keeps attachments local. Existing linked accounts retain their settings. Use /settings to switch modes.

Offline mode uses the local parser. To use the configured Groq account for natural language and document interpretation set mode to groq. To transcribe voice notes set voice to true. This sends audio to Groq and returns a transcript for review. Send the corrected text to issue a command. External service limits and charges may apply. Telegram bot chats are not end-to-end encrypted. Avoid sending sensitive files.

For direct API reminders POST /notifications/telegram with {"session_ids":[12],"minutes_before":15,"consent":false}. Inspect the preview and change consent to true to queue the messages. DELETE /notifications/telegram/{key} cancels a pending alert.

## Troubleshooting

Keep Docker Desktop, Redis, the API, Celery worker and Beat running and the laptop awake. For a reboot use [the Windows startup guide](workers.md). The polling thread starts with the API. A second polling instance or an existing webhook can prevent updates. Do not use two apps with the same token. If the token is rejected, check BotFather and rerun the hidden prompt. For a missing reminder check the selected time zone and notification history. Stale jobs more than five minutes late are skipped. An uncertain network result is recorded as unknown to avoid duplicate sends.

[Telegram bots](https://core.telegram.org/bots) | [Bot API](https://core.telegram.org/bots/api) | [Groq speech to text](https://console.groq.com/docs/speech-to-text)

Use /tasks to see open work grouped by priority and /overdue for missed deadlines. Send /task 4 to view task 4, including progress and remaining time. Deadlines use the time zone in PlanWise preferences. Longer lists continue with /page 2.

## Phase 8.6 Telegram dashboard

Start with `/home`. Tap Timeline to browse dates, or use `/today` and `/tomorrow`. Gaps only describe time between PlanWise sessions. Check your calendar before treating them as free time.

- `/tasks` opens active goals and their milestones. Other tasks are grouped by priority. Tap a milestone to find its next session.
- `/focus` opens the current timer. The worker updates the latest running timer card about once a minute. Leaving that card stops its refresh. Timing continues on the server. The extra 15 minutes option is limited to flexible, unlocked local sessions without a Google Calendar link and checks availability and deadlines.
- Reschedule previews changes. Review them before accepting locally. Publishing to Calendar remains separate.
- `/week` summarizes the previous seven full local days. View chart or `/chart` generates a PNG locally from recorded work, grouped by session start date.
- `/settings` changes the dashboard style (Minimal, Smart or Detailed) and toggles daily and Monday reports. Charts are requested separately. `/stop` silences reminders and stops the current card refresh.

Use /stats for the [Phase 9 productivity dashboard and optional reviews](analytics.md).

## Owner approval and the assistant trial

A PlanWise account gets four successful assistant requests in total across chat, uploads and Telegram, including voice transcription. An upload with a caption counts once. Sending the resulting voice transcript as a separate assistant message counts again. Basic navigation, access checks and confirming a pending preview do not use a slot. Direct task management and scheduler APIs are separate from this assistant allowance. Restarting or relinking does not replenish the trial. A new account has its own trial.

1. Users link Telegram as usual. Send /access to see the PlanWise username and remaining requests.
2. In your private admin chat, send /code followed by the exact PlanWise username. The bot checks both TELEGRAM_ADMIN_ID (the numeric private Telegram ID) and TELEGRAM_ADMIN_USERNAME (the linked PlanWise username). Admin issuance stays disabled until both match. Configure them in .env for development or .env.production for Docker, then restart the bot. Never publish personal IDs or tokens in the repository.
3. Copy just the /verify line and send it privately to that user. Codes are account-bound, stored as digests, single use, valid for 24 hours, and superseded by the next /code for that username. Telegram chat history may contain the original code. Remove sensitive messages when finished.
4. The user sends /verify CODE to the linked bot or submits {"code":"CODE"} to authenticated POST /user/access/verify. GET /user/access returns the same status as /access. Email verification remains independent. Owner approval removes the trial cap but preserves provider limits.

There is no required BotFather change. Optionally add these lines to the existing /setcommands list, preserving existing commands. Keep /code private.

    access - Check remaining assistant requests
    verify - Redeem your personal access code

The limit is configured with ASSISTANT_TRIAL_LIMIT (default 4). Existing accounts start at zero counted requests and need their own approval, including the owner's account. The owner can issue their own code even after exhausting the trial. An in-flight request reserves a slot before provider calls. Normal exceptions release it. An abrupt process crash can leave a reservation counted.

## Phase 10.7 · Calendar choices

Request a meeting with a date, start, duration and lead time. If Google is disconnected, **Add to Google Calendar** opens a prefilled editor. Check alerts, busy/free status and any annual repeat, then save in Google. The link contains event details. Keep it private. Opening it does not confirm anything to PlanWise.

- **Preview Telegram reminders** prepares timed alerts. Review and reply **confirm Telegram** to queue them. For an all-day event or birthday, use the calendar options or request a separate timed reminder.
- **Download calendar (.ics)** sends a private snapshot. Import it once and check your calendar application's alert settings. Timetables expand into individual classes. Excluded dates are omitted. Birthday files carry a yearly repeat.
- **Connect Google for sync** starts optional authorization. Return to the original conversation and use the appropriate explicit command (confirm reminder, confirm timetable or publish). An unverified Google app warning may appear. Do not publish if you already imported the same items.
- After confirming local work, use /export 3 for the remaining scheduled sessions of schedule 3. Use /add 12 for a manual editor link to session 12, including when already connected. Session IDs and schedule IDs differ.
- A changed preview invalidates the old preview download and Telegram buttons. Static links and downloaded files cannot be recalled. The handoff does not track events you save manually.
