import django.db.models.deletion
from django.db import migrations, models


def fill_the_store(apps, schema_editor):
    """From the operations that still exist. A copy without its store never counts."""
    copies = apps.get_model("backup", "BackupCopy").objects
    stores = apps.get_model("backup", "Repository").objects
    for copy in copies.exclude(operation=None).select_related("operation").iterator():
        revision = copy.operation.plan_revisions.order_by("-number").first()
        effects = revision.content.get("effects", []) if revision else []
        store = effects[0].get("store") if effects else None
        if stores.filter(pk=store).exists():
            copies.filter(pk=copy.pk).update(repository_id=store)


class Migration(migrations.Migration):

    dependencies = [
        ('backup', '0005_copy_retries'),
    ]

    operations = [
        migrations.AddField(
            model_name='backupcopy',
            name='look_tried_at',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='backupcopy',
            name='repository',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='backup.repository'),
        ),
        migrations.AddField(
            model_name='backupcopy',
            name='seen_at',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='backupcopy',
            name='unseen_since',
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name='backupcopy',
            name='unseen_why',
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.RunPython(fill_the_store, migrations.RunPython.noop),
    ]
