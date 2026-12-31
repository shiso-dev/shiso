from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agents", "0010_agent_server_keys")]

    operations = [
        migrations.AddField(
            model_name="agent",
            name="server_keys_since",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
