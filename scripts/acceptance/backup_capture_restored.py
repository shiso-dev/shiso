# Runs inside `odoo shell` for scripts/acceptance/backup_capture.sh, on an Odoo started on a
# restored backup: Odoo itself reads every attachment, whatever the backup's own checks said.
# ruff: noqa: F821  (env comes from the shell)
import glob
import hashlib
import json

env.cr.execute("SELECT id, checksum FROM ir_attachment WHERE store_fname IS NOT NULL")
rows = env.cr.fetchall()
wrong = 0
for i, sha1 in rows:
    data = env["ir.attachment"].browse(i).raw or b""
    wrong += hashlib.sha1(data).hexdigest() != sha1
[path] = glob.glob("/from/capture/backup/*-????????/manifest.json")
with open(path) as f:
    expected = json.load(f)["attachments"]["in_filestore"]
if wrong or len(rows) < 100 or len(rows) != expected:
    print(f"WRONG: {wrong} of {len(rows)} attachments, {expected} expected")
else:
    print(f"every attachment reads back with its SHA-1: {len(rows)}")
