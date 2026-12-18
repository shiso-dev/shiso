from django.db import migrations


class Migration(migrations.Migration):
    """An invitation is a pending `AccountToken` (decision 0164, point 6), no longer a `User`."""

    dependencies = [("accounts", "0024_rename_external_ids")]

    operations = [
        migrations.DeleteModel(name="Invitation"),
        migrations.CreateModel(
            name="Invitation",
            fields=[],
            options={"proxy": True, "indexes": [], "constraints": []},
            bases=("accounts.accounttoken",),
        ),
    ]
