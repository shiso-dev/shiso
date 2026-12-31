# After somebody took over SHISO

For the administrator of the SHISO server, when somebody else had access to that server, to the database together with the keys in `.env`, or to an administrator's account.

Whoever had the server also had every key in `.env`. With those he can read every stored secret and sign orders for your servers, now and later, from anywhere, until each key is changed. Work in this order: a new key that is stored while the old ones still count can be read as well, and accounts, API tokens and invitations of his go on working after a change of keys, until you remove them.

1. Stop SHISO and set it up on a clean server. Use a backup from before the takeover if you know when it was.
2. Change the keys in `.env`.
   - New keys first, the old ones after them: `SHISO_VAULT_KEYS`, `SHISO_IDEMPOTENCY_KEYS` and `SHISO_MFA_ENCRYPTION_KEY`.
   - A new `SHISO_SECRET_KEY`, and no old one in `SHISO_SECRET_KEY_FALLBACKS`. This signs everybody out.
   - New passwords for every database role, in `.env` and in PostgreSQL itself (`ALTER ROLE ... PASSWORD`).
   - A new `SHISO_RECOVERY_KEY`. It opens backups: the password of a store of backups is calculated from this key and the store's path, so whoever copied it can open every backup made with it that he can reach. This version makes no backup with it yet (a backup stays on the server where it was made, [allow-backups.md](allow-backups.md)), so replace it and keep no old one. A key that backups were made with stays behind the new one (`new,old`) for as long as they are kept, and they still open with the copied key: changing it does not lock them.
   - A new certificate with a new private key for SHISO's address, and the old certificate revoked. Whoever copied the old key can pretend to be SHISO towards your servers.
   - In containers (`deploy/prod/compose.yaml`) each of these is a file in `/etc/shiso/secrets/`, not a line in a settings file: `session_key`, `vault_keys`, `mfa_key`, `idempotency_keys`, `recovery_key` and the passwords. Change the files, then `docker compose up -d --force-recreate`; the head of `compose.yaml` says how a database password is changed.
3. Encrypt everything again: `manage.py rotate_secret_keys`. Then take the old keys out of `.env` and check with `manage.py rotate_secret_keys --check`. This is not about the recovery key: one that kept backups need stays in `SHISO_RECOVERY_KEY`.
4. Make a new key for signing orders: `manage.py replace_signing_key`. It prints the new public key and leaves two lines in the audit log, one for the key and one for the stored secret.
5. Start SHISO so that only you reach it, for example behind a firewall rule for your own address, and look at the people: remove administrators, service accounts, API tokens, open invitations and grants that you do not know, give the other administrators new passwords, and set up two-step sign-in again for every person (the secrets of their phone apps were readable too). Read the audit log since the takeover. Revoke the agent of each server that you do not trust ([agent-install.md](../agent-install.md#revoke)). Then open SHISO for everybody.
6. Give the new key to every server on which SHISO may work. One command for each server, whatever runs there:

   ```sh
   sudo shiso-agent job allow server --approval-key '<the new public key of step 4>'
   ```

   It prints the old key with `-` and the new one with `+`. Compare the new one with step 4, and answer `yes` only then. The folder of the backups and the user of PostgreSQL stay as they were. From then on nothing that the old key signed counts there, for no environment.

   > Warning: until you have done this, a server with the old key still accepts orders signed with it, and refuses those of SHISO.

   `sudo shiso-agent job list` says in its first line which key a server has. One that says `nobody allowed it` has none, and nothing has to be done there. If you do not trust a server's yes at all, `sudo shiso-agent job remove server` takes it back.
7. Change every other secret where it is used, then enter the new value in SHISO: the passwords of the mail servers, the signing secrets and headers of the alert channels, and what is under **Settings > Secrets**. Encrypting them again does not help, because the values themselves were readable.

Somebody who can write to the database can put an old text of a secret back under its own name, and SHISO cannot tell. The text is worthless once no key opens it: after you have replaced a secret for this reason, put a new key first in `SHISO_VAULT_KEYS`, run `manage.py rotate_secret_keys` and take the old key out.

## When the key of the vault was lost

Without the key in `SHISO_VAULT_KEYS` nobody can read the stored secrets, SHISO included, and `rotate_secret_keys` stops at the first one it cannot read.

1. Look for the old key first, for example in a backup of `.env`, and put it back as the last one of the list.
2. If it is gone: `manage.py rotate_secret_keys --check` lists the number and the name of each secret that cannot be read. Enter those again on their screens, or delete them. If the key turns up after an upgrade, see [the last section](#when-an-upgrade-says-that-no-key-opens-a-secret).
3. SHISO's own signing key is on no screen. `manage.py replace_signing_key` makes a new one without reading the old one. Then step 6 above.
4. `manage.py rotate_secret_keys` works again when no unreadable secret is left.

## When an upgrade says that no key opens a secret

Each secret is encrypted together with its name, so that its text is of no use in the place of another. The upgrade that brought this writes the existing secrets again. One that no key opens is left as it was, and the upgrade prints its number and its name. SHISO refuses to read it from then on.

If you find its key later, put it back at the end of `SHISO_VAULT_KEYS` and stop SHISO. Then run `scripts/migrate.sh vault 0001`, `scripts/migrate.sh`, and start SHISO.
