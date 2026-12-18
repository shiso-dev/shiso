"""The four staff roles and their starting capability levels (the approved matrix).

Seeded from `accounts/data/roles.xml` since decision 0161; `seed` is kept empty (history).

Frozen copy of the "Approved starting defaults" table in access-permissions-proposal.md: one
(level, original cell text) per role, in ROLES order. Administrators may change rows later.
"""

from django.db import migrations

ROLES = [
    ("administrator", "Administrator"),
    ("developer", "Developer"),
    ("operations", "Operations staff"),
    ("functional_consultant", "Functional consultant"),
]


def seed(apps, schema_editor):
    """Moved to accounts/data/roles.xml, loaded right after migrate (decision 0161)."""


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_roles_and_grants"),
    ]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
