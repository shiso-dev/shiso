from django.db import migrations


def seed(apps, schema_editor):
    """Moved to tenancy/data/installation.xml, loaded right after migrate (decision 0161)."""


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0001_initial'),
    ]

    operations = [
        # Its id names every workflow (operation:<installation-id>:<operation-id>); no reverse
        # needed, the table itself goes when tenancy is unapplied.
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
