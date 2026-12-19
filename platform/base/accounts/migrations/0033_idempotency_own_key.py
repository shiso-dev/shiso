"""The idempotency store gets its own key (AR51). Stored responses were encrypted with the MFA key.

No row is carried over: a row lives 24 hours at most and only protects a client that retries a
request it has not seen answered, so after this migration at most one request that was in flight
during the upgrade can run a second time. Keeping the rows would need the MFA key in the new
store's code path, which is what this change removes.
"""

from django.db import migrations


def forget_stored_responses(apps, schema_editor):
    apps.get_model("accounts", "IdempotencyRecord").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0032_action_views_replace_catalogue_view"),
    ]

    operations = [
        migrations.RunPython(forget_stored_responses, migrations.RunPython.noop),
    ]
