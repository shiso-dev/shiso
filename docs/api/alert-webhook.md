# Alert webhook

A webhook channel POSTs one JSON body for each alert, signed as
[Standard Webhooks](https://www.standardwebhooks.com) v1. The channel's address must be `https`;
a redirect is never followed. Any `2xx` answer is success; anything else is retried with backoff
(1, 5, 30 and 120 minutes by default), and given up after 5 tries by default. Both are settings
(`base.mail_retry_minutes` and `base.mail_max_attempts`), which email shares.

## Headers

| Header | Value |
|---|---|
| `webhook-id` | `msg_<delivery>`: the same for every retry of one message, different for every message. De-duplicate on it. |
| `webhook-timestamp` | Seconds since 1 January 1970 (UTC). |
| `webhook-signature` | One `v1,<base64>` entry for each active secret, separated by spaces. |

## Body

```json
{"incident_id":"42","state":"triggered","severity":"critical","kind":"opened","event_type":"health_down","environment":"Acme ERP / Production","project":"Acme ERP","server":"","link":"https://shiso.example/incidents/42"}
```

`incident_id` is stable for the life of the incident. `state` is `triggered` (a new alert or a
reminder) or `resolved` (the incident recovered). `severity` is `info`, `warning` or `critical`.
`server` is the server's name, on one line, when the alert is about a server; `environment` and
`project` are then empty. All three are empty for an alert about SHISO itself.
There are no log lines and no secrets in a body. The heartbeat is a body with `"type":"heartbeat"`.

## Verify

1. Reject the message if `webhook-timestamp` is more than 5 minutes from your clock.
2. Take the key: the base64 text after `whsec_` in the secret, decoded.
3. Compute HMAC-SHA256 over the text `id.timestamp.body`: the `webhook-id`, a dot, the
   `webhook-timestamp`, a dot, and the raw request body exactly as received.
4. Encode the result as base64 and compare it, in constant time, with each `v1,` entry of
   `webhook-signature`. One match is enough.

While a secret is being changed, up to two secrets are active and the header carries one entry for
each, so a receiver that knows either secret verifies the message.

## Worked sample

```
secret: whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw
id: msg_p5jXN8AQM9LWM0D4loKWxJek
timestamp: 1614265330
body: {"test": 2432232314}
signature: v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=
```
