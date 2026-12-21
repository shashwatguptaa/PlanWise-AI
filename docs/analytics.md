# Phase 9 · Productivity reports

Open [Swagger](http://127.0.0.1:8011/docs), authorize as your PlanWise user and expand **Productivity**. The API and Telegram use the same calculation code. No new keys, services, database migrations or model training are required.

## Try a report

1. Send `/stats` in a linked private Telegram chat. Use `/daily`, `/week` or `/month` for a comparison. The weekly report covers the seven full local dates before today. The monthly report uses the calendar month, including future bookings. Its weekly totals group days 1–7, 8–14 and so on.
2. Open **Charts** for weekly focus, category totals, estimated vs actual time, goal milestones, monthly activity, workload or a heatmap. `/heatmap` shows logged minutes in three-hour bands for 90 days. Images are generated on demand locally.
3. Try `/goals`, `/workload`, `/patterns` and `/insights`. Timing suggestions compare at least two groups with five resolved sessions each. Applying a suggested focus window or duration is optional and affects future plans. You can undo changes via PUT /preferences.
4. Ask “How much time have I spent learning FastAPI this month?”, “Am I overloaded?”, “When should I study DSA?” or “How many deadlines did I miss this month?”. Recognized questions run locally. Timing suggestions are based on overall personal history. Use offline chat mode if you want to avoid sending other prompts to Groq.

## Add forgotten work

Use `/tasks` to find the ID. Send “Log #12 yesterday from 5 PM to 7 PM” and check the preview. Reply “confirm log” or “cancel” in that conversation. The task stays open until explicitly completed.

In Swagger, use POST /work/log. Replace the ID and example timestamps with a real session in the past. Set confirm to true only after reviewing the preview.

```json
{
  "task_id": 12,
  "start": "2026-12-19T17:00:00+05:30",
  "end": "2026-12-19T19:00:00+05:30",
  "confirm": false
}
```

Use whole minutes and explicit offsets, up to 24 hours per entry. The server rejects overlap with timer or manual work. Pauses are excluded. Existing aggregate task edits without timestamps cannot be checked for overlap. Avoid logging the same time through both methods.

## Optional reviews and feedback

Use /settings, or PUT /integrations/telegram/preferences with just the fields you want to change.

```json
{"evening": true, "evening_hour": 21, "monthly": true, "hour": 8, "feedback": true}
```

Evening reviews use the chosen local evening hour. The hour field controls the morning agenda, Monday review and first-of-month review of the previous month. Keep Telegram reminders enabled, the computer awake, and the API, Redis, worker and Beat running. All new options default to off. Feedback appears on the completed Telegram timer card. The API accepts POST /sessions/{id}/feedback with difficulty (easy, just right, difficult) and timing (too short, enough, too long). The latest rating appears in history.

## Reading the numbers

- GET /analytics/overview, /categories, /estimates and /deadlines under the same prefix accept inclusive start and end dates, defaulting to 30 days. Daily, weekly and monthly accept an optional day. Dates use the current PlanWise timezone.
- Work is split at local midnight. Scheduled sessions use their local start date. A task is counted once per period, regardless of session count. Manual entries contribute time without adding scheduled sessions. Tasks completed without recorded time are excluded from estimate comparisons.
- Reports use current bookings and task metadata. Moving, reopening, editing or deleting records can change prior reports. Original booking values appear in /analytics/history for new bookings. Older missing snapshots remain blank. Deleting a task also deletes its associated history.
- The workload check covers dated tasks due before the end of the selected horizon plus overdue work. It uses your availability, existing bookings, calendar busy time when connected, daily limits and breaks around bookings. Remaining free slots are optimistic. New breaks, dependencies and minimum session lengths can reduce usable time. Check a schedule draft before relying on the fit. Goal capacity checks cover up to 90 days. Goal pacing compares weighted progress with elapsed time using a five percentage point margin.
- GET /analytics/export downloads your private session CSV. Each row represents one session. Task totals can repeat. Sum worked_seconds for work time. For later research, separate booking-time inputs from outcomes. Current titles, revised slots, feedback, actual time and completion labels can contain later information. Keep exports private.
