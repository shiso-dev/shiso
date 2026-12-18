"""An audit row's client link no longer blocks deleting the client (decision 0176 Q3).

Audit rows are never rewritten, not even by a referential action, so the link keeps no database
constraint: a deleted client leaves its id on old rows. Going backwards re-adds the constraint, which
fails once a client with audit rows has been deleted (its id is dangling).
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('audit', '0003_audit_event_type'),
        ('tenancy', '0005_client_contact_details'),
    ]

    operations = [
        migrations.AlterField(
            model_name='auditevent',
            name='client',
            field=models.ForeignKey(blank=True, db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='tenancy.client'),
        ),
    ]
