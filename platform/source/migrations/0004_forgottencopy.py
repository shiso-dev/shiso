from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("source", "0003_repository_mark")]

    operations = [
        migrations.CreateModel(
            name="ForgottenCopy",
            fields=[("repository", models.BigIntegerField(primary_key=True, serialize=False))],
        ),
    ]
