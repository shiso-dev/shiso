from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("backup", "0006_copy_seen"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="repository", name="backup_one_store"),
        migrations.AddField(
            model_name="repository",
            name="closed_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="repository",
            name="closed_why",
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.AddField(
            model_name="repository",
            name="lock_seen_through",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="repository",
            name="lock_seen_sum",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="repository",
            name="locks_failed_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="repository",
            name="locked_at_least_until",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="repository",
            name="locks_looked_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="repository",
            name="locks_tried_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="repository",
            name="number",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AlterField(
            model_name="backupcopy",
            name="unseen_why",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddConstraint(
            model_name="repository",
            constraint=models.UniqueConstraint(
                fields=("environment", "destination", "key", "period", "number"),
                name="backup_one_store",
            ),
        ),
    ]
