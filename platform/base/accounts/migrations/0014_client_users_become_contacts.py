"""Decision 0134: the client-user role is removed; its accounts become contacts of their client.

A user whose grants were all client-user grants gets a `ClientContact` on each client those grants
reach, loses the grants, gets an unusable password and is deactivated. The row stays: the audit
log's `actor` is a PROTECT foreign key to the user. A user who also holds a staff grant keeps the
account and the staff grants. Backwards is a no-op: contacts stay, the role is not recreated.
"""

from django.contrib.auth.hashers import make_password
from django.db import migrations

ROLE = "client_user"


def convert(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    Grant = apps.get_model("accounts", "Grant")
    User = apps.get_model("accounts", "User")
    Contact = apps.get_model("tenancy", "ClientContact")
    Project = apps.get_model("tenancy", "Project")
    Environment = apps.get_model("tenancy", "Environment")
    role = Role.objects.filter(key=ROLE).first()
    if role is None:
        return
    for user in User.objects.filter(grants__role=role).distinct():
        mine = list(user.grants.all())
        if all(g.role_id == role.pk for g in mine):
            client_ids = set()
            for g in mine:
                if g.client_id:
                    client_ids.add(g.client_id)
                elif g.project_id:
                    client_ids.add(Project.objects.get(pk=g.project_id).client_id)
                elif g.environment_id:
                    client_ids.add(Environment.objects.get(pk=g.environment_id).client_id)
            name = f"{user.first_name} {user.last_name}".strip() or user.username
            if user.email:  # a contact is reached by email: without one there is nothing to keep
                for client_id in client_ids:
                    Contact.objects.get_or_create(
                        client_id=client_id, email=user.email, defaults={"name": name}
                    )
            user.password = make_password(None)  # unusable
            user.is_active = False
            user.save(update_fields=["password", "is_active"])
    Grant.objects.filter(role=role).delete()
    role.delete()  # its capability rows go with it (CASCADE)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0013_idempotency_record"),
        ("tenancy", "0004_clientcontact"),
    ]

    operations = [migrations.RunPython(convert, migrations.RunPython.noop)]
