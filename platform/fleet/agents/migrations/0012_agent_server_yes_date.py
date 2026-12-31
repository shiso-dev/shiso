from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agents", "0011_agent_server_keys_since")]

    operations = [
        migrations.AddField(
            model_name="agent",
            name="server_yes_date",
            field=models.CharField(blank=True, db_default="", max_length=20),
        ),
    ]
