"""An incident's title is the name alone: "Production: Service stopped" becomes "Production"."""

from typing import Any

from django.db import migrations


def take_the_kind_out(apps: Any, schema_editor: Any) -> None:
    incidents = apps.get_model("monitoring", "Incident").objects
    for pk, subject in incidents.filter(subject__contains=": ").values_list("pk", "subject"):
        name, kind = subject.rsplit(": ", 1)
        # only the scheduled jobs carry a list of names after the kind
        if name == "Scheduled jobs" and " (" in kind:
            name += kind[kind.index(" (") :]
        incidents.filter(pk=pk).update(subject=name)


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0009_alertrule_unit")]
    operations = [migrations.RunPython(take_the_kind_out, migrations.RunPython.noop)]
