# mail

The chatter: the history of a record, written when it changes.

## Django apps

- `mail`: messages, notes and tracked changes with their values, followers and the subtypes they choose, notifications, files, and each person's choice of bell or email.

A record's form shows the chatter when it has `<chatter/>` as the last node and its model has a `MailThread` extension. Whoever can read the record can read and post, with one exception: the chatter of a client or project takes a grant that covers it, so a person who has only one of its environments does not see it. Every route, mention and notification asks `mail.access`. A mention is stored by the person's ID and shown with the name they have now: whatever shows a stored text goes through `mail.mention`. A text has at most 65,536 characters.

The browser part is `web/src/features/mail`, registered as the view widget `chatter`; it loads with the first record that has one. The gear menu's Clear history opens `HistoryDialog` (`dialog="history"`), which sends the number of entries it shows.

## Files

Files are kept by checksum in the folder `SHISO_FILESTORE_DIR` names (default: `filestore` beside `platform`). Every process that deletes records needs the same folder. A backup of SHISO needs this folder as well as the database.

## Depends on

- `base`

## Settings

- `mail.attachment_max_mb`: all files of one message together (25 MB).
- `mail.notification_retention_days`: read notifications are deleted after this many days (180). Unread ones stay.
