import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.RenameModel(old_name="SetupToken", new_name="AccountToken"),
        migrations.AddField(
            model_name="accounttoken",
            name="purpose",
            field=models.CharField(
                choices=[("setup", "Setup"), ("invite", "Invite")], default="setup", max_length=10
            ),
        ),
        migrations.AlterField(
            model_name="accounttoken",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="tokens",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
