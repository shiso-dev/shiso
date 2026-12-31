from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("mail_server", "0003_password_reserved_name")]

    operations = [
        migrations.AddField(
            model_name="outgoingmail",
            name="attempted_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.AddIndex(
            model_name="outgoingmail",
            index=models.Index(
                fields=["source", "address", "attempted_at"], name="outgoing_mail_turn"
            ),
        ),
    ]
