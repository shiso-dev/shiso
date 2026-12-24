from django.db import migrations, models

import source.models.repository


def one_each(apps, schema_editor):
    """The default of a new column is worked out once for all rows."""
    for repository in apps.get_model("source", "Repository").objects.all():
        repository.mark = source.models.repository.new_mark()
        repository.save(update_fields=["mark"])


class Migration(migrations.Migration):
    dependencies = [("source", "0002_keys_go_with_the_module")]

    operations = [
        migrations.AddField(
            model_name="repository",
            name="mark",
            field=models.CharField(
                default=source.models.repository.new_mark, editable=False, max_length=32
            ),
        ),
        migrations.RunPython(one_each, migrations.RunPython.noop),
    ]
