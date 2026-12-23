# Runs inside `odoo shell` for scripts/acceptance/backup_capture.sh (Odoo 17 to 20): makes load, and
# does what a user would do when the Go test asks for it with a file <what>.ask in the shared
# folder.
# It never calls the file cleanup itself: only Odoo's scheduler and its "Run manually" button do.
# ruff: noqa: F821  (env comes from the shell)
import os
import random
import threading
import time

SHARED = os.environ["BACKUP_CAPTURE_SHARED"]
STORE = env["ir.attachment"]._filestore()
Attachment = env["ir.attachment"]
pool = [os.urandom(random.randint(500, 50000)) for _ in range(15)]  # contents several rows share
ids, partners = [], []
operations = 0
loading = False
slow = None

PNG = (  # one pixel
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAA"
    "DUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def create(data):
    return Attachment.create(
        {"name": "capture", "raw": data, "res_model": "capture.load", "res_id": 0}
    )


def operate():
    """One change, committed or not: new, changed, deleted, shared and hidden attachments."""
    global operations
    r = random.random()
    if r < 0.45 or len(ids) < 50:
        shared = random.random() < 0.25
        data = random.choice(pool) if shared else os.urandom(random.randint(1000, 60000))
        ids.append(create(data).id)
    elif r < 0.65:
        Attachment.browse(random.choice(ids)).write({"raw": os.urandom(5000)})
    elif r < 0.85:
        Attachment.browse(ids.pop(random.randrange(len(ids)))).unlink()
    elif r < 0.92:
        create(os.urandom(3000))
        env.cr.rollback()
    else:
        partners.append(env["res.partner"].create({"name": "capture", "image_1920": PNG}).id)
        if len(partners) > 20:
            env["res.partner"].browse(partners.pop(0)).unlink()
    env.cr.commit()
    operations += 1


def ask_orphan():
    attachment = create(os.urandom(4000))
    env.flush_all()
    name = attachment.store_fname
    env.cr.commit()
    attachment.unlink()
    env.cr.commit()
    old = time.time() - 7 * 24 * 3600  # Odoo 20 only deletes what has been waiting for a while
    os.utime(os.path.join(STORE, "checklist", name), (old, old))
    return name


def ask_upload():
    create(b"uploaded during the backup")
    env.cr.commit()
    return "ok"


def ask_manual():
    env.cr.rollback()  # a click is a request with a transaction of its own
    env.invalidate_all()
    try:
        env.ref("base.autovacuum_job").method_direct_trigger()
    except Exception as e:
        env.cr.rollback()
        env.invalidate_all()
        return f"refused: {type(e).__name__}: {e}"
    env.cr.commit()
    return "ran"


def on_checklist():
    """An attachment whose file the next cleanup looks at, on Odoo 20 too."""
    attachment = create(os.urandom(4000))
    env.flush_all()
    name = attachment.store_fname
    env.cr.commit()
    checklist = os.path.join(STORE, "checklist", name)
    os.makedirs(os.path.dirname(checklist), exist_ok=True)
    open(checklist, "ab").close()
    old = time.time() - 7 * 24 * 3600
    os.utime(checklist, (old, old))
    return attachment.id, name


def ask_slowcleanup():
    """Keep the next cleanup waiting: 17 to 19 lock the whole table, 20 the rows it looks at."""
    global slow
    attachment, _ = on_checklist()
    slow = env.registry.cursor()
    slow.execute("UPDATE ir_attachment SET name = name WHERE id = %s", [attachment])
    return "ok"


def ask_slowcleanup_end():
    slow.rollback()
    slow.close()
    return "ok"


def run_manually():
    """The button "Run manually", in a request of its own."""
    global manual
    threading.current_thread().dbname = env.cr.dbname
    try:
        with env.registry.cursor() as cr:
            env(cr=cr).ref("base.autovacuum_job").method_direct_trigger()
        manual = "ran"
    except Exception as e:
        manual = f"error: {e!r}"


def ask_manualcleanup():
    """Press "Run manually" while the deletion of one attachment is not committed: it waits."""
    global slow, manual, button
    attachment, name = on_checklist()
    slow = env.registry.cursor()
    slow.execute("DELETE FROM ir_attachment WHERE id = %s", [attachment])
    manual = "running"
    button = threading.Thread(target=run_manually)
    button.start()
    return name


def ask_manualcleanup_end():
    slow.commit()
    slow.close()
    return "ok"


def ask_manualcleanup_result():
    button.join(60)
    return manual


def blocked(count):
    """Wait until this many sessions wait for a lock."""
    for _ in range(100):
        with env.registry.cursor() as cr:
            cr.execute(
                "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid)"
                " WHERE a.datname = current_database() AND NOT l.granted"
            )
            if cr.fetchone()[0] >= count:
                return
        time.sleep(0.05)
    raise RuntimeError("nobody waits")


def upload(data):
    with env.registry.cursor() as cr:
        Attachment.with_env(env(cr=cr)).create({"name": "lost", "raw": data})


def ask_lost():
    """Odoo 17 and 18 lose a file on their own: an upload writes its file, and its row waits for the
    table that the cleanup has locked. The cleanup finds a file without a row and deletes it.
    No backup runs."""
    ask_slowcleanup()  # hold the cleanup back until the upload has written its file
    cleanup = threading.Thread(target=run_manually)
    cleanup.start()
    blocked(1)
    other = threading.Thread(target=upload, args=[os.urandom(4000)])
    other.start()
    blocked(2)
    ask_slowcleanup_end()
    cleanup.join(60)
    other.join(60)
    env.cr.rollback()
    return Attachment.search([("name", "=", "lost")]).store_fname


def ask_repair():
    """Delete the attachments whose file Odoo has lost."""
    env.cr.rollback()
    env.cr.execute("SELECT id, store_fname FROM ir_attachment WHERE store_fname IS NOT NULL")
    lost = [i for i, name in env.cr.fetchall() if not os.path.exists(os.path.join(STORE, name))]
    env.cr.execute("DELETE FROM ir_attachment WHERE id = ANY(%s)", [lost])
    env.cr.commit()
    env.invalidate_all()
    ids[:] = Attachment.search([("res_model", "=", "capture.load")]).ids
    return str(len(lost))


def ask_load():
    global loading
    loading = True
    return "ok"


def ask_load_end():
    global loading
    loading = False
    return "ok"


def ask_operations():
    return str(operations)


for _ in range(300):
    operate()
open(os.path.join(SHARED, "ready"), "w").close()
end = time.time() + 900
while time.time() < end and not os.path.exists(os.path.join(SHARED, "stop")):
    asked = [f for f in os.listdir(SHARED) if f.endswith(".ask")]
    for f in asked:
        os.unlink(os.path.join(SHARED, f))
        what = f[: -len(".ask")]
        try:
            answer = globals()["ask_" + what.replace("-", "_")]()
        except Exception as e:
            env.cr.rollback()
            answer = f"error: {e!r}"
        with open(os.path.join(SHARED, what + ".tmp"), "w") as out:
            out.write(answer)
        os.rename(os.path.join(SHARED, what + ".tmp"), os.path.join(SHARED, what + ".answer"))
    if loading:
        try:
            operate()
        except Exception:  # the cleanup's lock made this change fail: a user would try again
            env.cr.rollback()
            env.invalidate_all()
            ids[:] = Attachment.search([("res_model", "=", "capture.load")]).ids
    elif not asked:
        time.sleep(0.05)
