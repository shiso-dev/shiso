"""People and access hides archived people. Former client users (0134) are archived.

Exactly the people migration 0014 turned into contacts are marked: inactive, unusable password, no
grants, and an email that matches a client contact. A person deactivated later is never archived.
"""

from django.db import migrations, models


def archive(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Contact = apps.get_model("tenancy", "ClientContact")
    emails = Contact.objects.values("email")
    User.objects.filter(
        is_active=False,
        is_service_account=False,
        password__startswith="!",  # Django's unusable-password marker
        grants__isnull=True,
        email__in=emails,
    ).update(is_archived=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0014_client_users_become_contacts"),
        ("tenancy", "0004_clientcontact"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="is_archived",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(archive, migrations.RunPython.noop),
    ]
