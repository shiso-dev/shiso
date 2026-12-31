from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("mail_server", "0004_outgoingmail_attempted_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="outgoingmail",
            name="caused_by",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddIndex(
            model_name="outgoingmail",
            index=models.Index(
                condition=models.Q(("caused_by__isnull", False)),
                fields=["caused_by", "created_at"],
                name="outgoing_mail_caused",
            ),
        ),
    ]
