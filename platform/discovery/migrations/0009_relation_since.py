from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("discovery", "0008_keep_rules")]

    operations = [
        migrations.AddField(
            model_name="relation",
            name="since",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
