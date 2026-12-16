# Operational incidents

An open incident is an unresolved persisted `OperationalAlert`, not a generic error counter or inferred outage.

Current automatic signals, when `operational_alerts` is enabled:
- `upload.bot.failed`: the bot upload task catches an exception; critical severity.
- `upload.user_session.failed`: the user-session upload task catches an exception; critical severity.

The first failure records an alert immediately. Repeats for the same upload job and transfer channel increment occurrences and update last-seen time rather than creating duplicates. A repeat reopens a resolved record. These signals can include transient failures before recovery; they do not mean permanent file loss. Successful retries do not currently auto-resolve the alert.

Delivery runs through the existing periodic Celery task and the configured owner Telegram bot/chat. Records remain visible if delivery is unconfigured or fails. Provider detail/error strings stay out of the owner list response. No customer notification feed exists. The old customer email preference did not send notifications; its nonfunctional UI control has been removed while preserving stored preference compatibility.

No error-rate threshold, latency threshold, backup-failure rule or external uptime detector currently creates incidents. Add separately tested producers and resolution rules before describing those conditions as monitored incidents. Owner console APIs require an active superuser session.
