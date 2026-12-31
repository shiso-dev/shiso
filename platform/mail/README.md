# mail

The chatter: the history of a record, written when it changes.

## Django apps

- `mail`: messages, notes and tracked changes with their values, followers and the subtypes they choose, notifications and files.

A record's form shows the chatter when it has `<chatter/>` as the last node and its model has a `MailThread` extension. Whoever can read the record can read and post, with one exception: the chatter of a client or project takes a grant that covers it, so a person who has only one of its environments does not see it. Every route, mention and notification asks `mail.access`. A mention is stored by the person's ID and shown with the name they have now: whatever shows a stored text goes through `mail.mention`. A text has at most 65,536 characters.

The browser part is `web/src/features/mail`, registered as the view widget `chatter`; it loads with the first record that has one. The gear menu's Clear history opens `HistoryDialog` (`dialog="history"`), which sends the number of entries it shows.

## The bell and the inbox

`routing.notify` writes one notification for each follower of the message's subtype and each person mentioned, never for the author or for somebody who cannot read the record. The inbox (`/inbox`) is a normal list of the engine over the person's own notifications; the bell reads the same list. Both show only what the person can open now, so a right that was withdrawn hides its notifications, and one that returns brings them back. Opening a record marks what was told about it as read (`web/src/features/mail/Chatter.tsx`).

An open page waits on `/api/v1/bus`, which the async process answers (`mail/live.py`). PostgreSQL's `NOTIFY` carries the person's ID and nothing else. When nobody answers there, the number is read with each page and when the window gets the focus.

## Emails

A person who chose **By email** in Preferences (`PersonSettings`, `preferences_api.py`) gets no notification in the bell: `routing.notify` queues one email for it in the posting transaction (`base.mail_server.queue`, source `mail.notification`), and counts the notification as read. The queue keeps no text. `outgoing/compose.py` writes the email at each attempt from the message as it is then, after asking again whether the person can still read the record. Deleting the message or the record, or Clear history, removes the emails that no sending has been tried for; a tried one is skipped at its next attempt. Without an active mail server a notification goes to the bell, and so does one whose email is given up or has no address left. Replies are not read.

A person whose email address somebody else changes is told in the bell. This is the one row of their own account they see without the right to read it (`inbox_api.new_address_of`).

One person or service account causes at most `mail.email_hourly_limit` of these emails in 60 minutes. The others are told in the bell, unread, and the audit log says so once an hour (`mail.email_limit_reached`). Sign-in, invitation and security emails and monitoring alerts do not count.

When an administrator changes an account's address, the address it had is told by email (`base.accounts.address_notice`), with no new address and no link.

Files are attached while the whole email stays under `mail.email_max_mb`, else linked; the process that sends needs `SHISO_FILESTORE_DIR` for attaching.

## Files

Files are kept by checksum in the folder `SHISO_FILESTORE_DIR` names (default: `filestore` beside `platform`). Every process that deletes records needs the same folder. A backup of SHISO needs this folder as well as the database.

## Depends on

- `base`

## Settings

- `mail.attachment_max_mb`: all files of one message together (25 MB).
- `mail.notification_retention_days`: read notifications are deleted after this many days (180). Unread ones stay.
- `mail.email_max_mb`: above this size the files of an email are links (10 MB).
- `mail.email_hourly_limit`: chatter emails one person or service account causes in an hour, at most (500).
