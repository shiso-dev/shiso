# monitoring

Health, metrics history, incidents and alerts for the servers and environments SHISO manages (decision 0170). Samples, incidents, alerts and channels. 

## Django apps

This module is one app, `monitoring`.

## Depends on

- `base`
- `fleet`
- `discovery`


## Alert channels (M06-5)

`dispatch()` writes one `Delivery` row for each recipient and channel and returns; the scheduled job `monitoring_send_due` (every minute) sends the due rows, retries with backoff (`base.mail_retry_minutes`, `base.mail_max_attempts`) and `monitoring_prune_deliveries` removes old rows (`monitoring.delivery_retention_days`). An email is handed to the outgoing mail queue (`base.mail_server`) at its first try; from then on the job `mail_send_queue` retries it and writes the result back to the delivery log. A new SHISO has the channels "In app" and "Email"; without an outgoing mail server an email is marked skipped, and the next alert after one is added goes out. Passwords, signing secrets and header values live in the vault (`base.vault`), named `shiso:monitoring.channel.<id>.<field>`. Settings > Alerts (administrators) edits channels, extra recipients and outgoing email, and shows the delivery log. The webhook format is in `docs/api/alert-webhook.md`.

### Add a chat channel (Slack, Teams, Telegram)

A chat add-on is a small module that registers one kind over the core webhook code:

1. Subclass `monitoring.channels.contract.ChannelKind`; set `key`, `contract = 1`, `fields` (the `Channel` columns its form shows) and `secrets`.
2. Implement `send(message, channel, recipient) -> SendResult`. A `Message` has only the fixed fields (incident id, kind, severity, event type, environment, project, link, server). Build the chat's JSON from them and call `monitoring.channels.webhook.post(channel, payload)` to get the signed, target-checked POST; or do your own call and return `SendResult(ok, error)`. Never raise. `SendResult(..., skipped=True)` means there is nothing to send with: the row is marked skipped and not retried.
3. Call `contract.register(YourKind)` from your app's `ready()`.

Core changes nothing: `dispatch()` finds your kind through the channel records of that `kind`. A kind with `per_person = False` is told only through an extra recipient that names its channel. See `tests/test_sample_channel_kind.py`.


## Settings

Declared in `data/configuration_setting_data.xml` (retention, reminders, delivery retry, heartbeat channel).
