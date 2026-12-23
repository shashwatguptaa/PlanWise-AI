---
name: planwise
description: Diagnose Telegram conversations, implement and test PlanWise AI phases, explain design decisions, and handle requested PlanWise releases. Use for this repository's assistant, scheduling, Calendar, and deployment workflows.
---

# PlanWise AI

## Start with the request

Explain each step in plain language. For a question, trace the behavior and answer it. For a change, state the expected user experience and identify the smallest fix. Check git status and preserve unrelated work. Treat screenshots as evidence. Distinguish a draft, a confirmed save and a delivered notification.

## Trace the behavior

Read only the relevant paths from the repository root.

- Telegram messages and buttons — docs/telegram.md and src/telegram/bot.py.
- Conversation state and routing — src/chat/router.py and src/agents/workflow.py.
- Times and reminder titles — src/agents/activity_text.py, src/agents/reminders.py and src/chat/language.py.
- Groq calls and counters — src/chat/parser.py and src/chat/usage.py.
- Delivery and retries — docs/workers.md. For API behavior consult docs/api.md.

Reproduce the exact wording with a fixed local time and timezone. Trace the selected branch before attributing an error to Groq. Prefer small readable functions and existing patterns.

## Check affected behavior

- For reminder changes, test spaced times like "11 30 pm", missing details, conflicts and explicit offsets. Keep the event time separate from the alert time. Respect the user's delivery preference and the Always ask default.
- For Calendar changes, cover disconnected and connected users, retries and preservation of event mappings during reconnect.
- For AI changes, test routine requests without model calls, ambiguous input, provider failure and account isolation. Treat title scores as rules. Report measured usage separately from estimates.
- Fake external calls in tests. Avoid real messages and calendar writes without explicit authorization. Keep credentials and chat contents out of logs and commits.

Add a regression test for the reported case. Run focused tests, then run these checks from the root for a code release.

    .venv\Scripts\python -m pytest tests -q --tb=short
    .venv\Scripts\ruff check src tests
    git diff --check

For a new phase, update Learnable/Phase-<number>.md and its local index when available. Explain what changed, why, one worked example, tradeoffs, tests and interview questions. Keep Learnable ignored.

## Release only when requested

Treat GitHub push and Azure deployment as separate actions. Check docs/deployment.md and compose.deploy.yml for current procedures. Verify private repository visibility and the intended branch before pushing. Stage only relevant files. Preserve existing network settings unless changes are requested.

For Azure, retain a rollback image, deploy the tested revision and verify readiness, bot, worker and scheduler. Restore the previous release if the rollout fails. Report commit, test results, deployment evidence and any unverified live behavior.
