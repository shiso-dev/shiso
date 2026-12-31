import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("mail", "0002_posting_and_followers"),
        ("mail_server", "0003_outgoingmail_attempted_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="mail",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="mail_server.outgoingmail",
            ),
        ),
    ]
