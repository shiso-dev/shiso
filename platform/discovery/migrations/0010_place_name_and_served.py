import re
from ipaddress import ip_address

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

BY_WORD = ("literal", "gateway", "unresolved")  # how a server was found that only a word names


def name_of(identity, name):
    """What the next scan calls this database (`database_server.place_name`); "": nothing."""
    where, _, port = identity.removeprefix("pg@").removesuffix(f"/{name}").rpartition(":")
    word = re.sub(r"^h\d+/(?:in (?:compose:[^/]*/|\w+:)[^/]*/)?", "", where)
    if word.startswith("/"):  # a path is each server's own
        host = re.match(r"h\d+(?=/)", where)
        word = host[0] + word if host else ""
    else:
        word = word.lower()
        try:
            address = ip_address(word)
        except ValueError:
            pass
        else:
            address = getattr(address, "ipv4_mapped", None) or address
            word = "" if address.is_loopback or address.is_unspecified else str(address)
    if word in ("", "localhost"):
        return ""
    port = port if re.fullmatch(r"[1-9][0-9]{0,4}", port, re.ASCII) else "5432"
    return f"{word}:{port}/{name}"


def name_databases(apps, schema_editor):
    Resource, PlaceName = (apps.get_model("discovery", m) for m in ("Resource", "PlaceName"))
    Relation = apps.get_model("discovery", "Relation")
    by_word = Relation.objects.filter(source=OuterRef("pk"), kind="on_server", basis__in=BY_WORD)
    rows = Resource.objects.filter(
        ~Q(identity__regex=r"^pg@h[0-9]+[:/]") | Exists(by_word), kind="database", place_name=None
    )
    found = {pk: name_of(*rest) for pk, *rest in rows.values_list("pk", "identity", "name")}
    found = {pk: text for pk, text in found.items() if text}
    texts = [PlaceName(text=t) for t in sorted(set(found.values()))]
    PlaceName.objects.bulk_create(texts, batch_size=1000, ignore_conflicts=True)
    ids = dict(PlaceName.objects.values_list("text", "pk"))
    with schema_editor.connection.cursor() as cursor:  # one statement: the table is locked
        cursor.execute(
            "UPDATE discovery_resource r SET place_name_id = n.place"
            " FROM unnest(%s::bigint[], %s::bigint[]) AS n(id, place) WHERE r.id = n.id",
            [list(found), [ids[text] for text in found.values()]],
        )
    schema_editor.connection.check_constraints()  # else the column gets no index


def doubt_earlier_links(apps, schema_editor):
    """What scans and assignments do from now on with the databases a service had before."""
    Relation = apps.get_model("discovery", "Relation")
    serves = Relation.objects.filter(kind="serves")
    current = serves.filter(last_scan=F("source__last_scan"))
    earlier = serves.exclude(last_scan=F("source__last_scan"))
    confirmed = current.filter(basis="administrator")
    confirmed.filter(since=None, source__in=earlier.values("source")).update(since=timezone.now())
    earlier.filter(source__in=confirmed.values("source")).update(kind="served", basis="former")
    earlier.filter(source__in=current.values("source")).update(basis="unconfirmed")


def keep_former_links(apps, schema_editor):
    """The version before knows one kind of link; there it waits for an administrator."""
    Relation = apps.get_model("discovery", "Relation")
    same = Relation.objects.filter(
        kind="serves", source=OuterRef("source"), target=OuterRef("target")
    )
    served = Relation.objects.filter(kind="served")
    served.filter(Exists(same)).delete()
    served.update(kind="serves", basis="unconfirmed")


class Migration(migrations.Migration):
    dependencies = [("discovery", "0009_relation_since")]

    operations = [
        migrations.CreateModel(
            name="PlaceName",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("text", models.CharField(max_length=500, unique=True)),
            ],
        ),
        migrations.AddField(
            model_name="resource",
            name="place_name",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="resources",
                to="discovery.placename",
            ),
        ),
        migrations.AlterField(
            model_name="relation",
            name="kind",
            field=models.CharField(
                choices=[
                    ("serves", "Serves"),
                    ("served", "Served"),
                    ("stored_in", "Stored In"),
                    ("on_server", "On Server"),
                    ("uses_server", "Uses Server"),
                    ("routes_to", "Routes To"),
                ],
                max_length=20,
            ),
        ),
        migrations.RunPython(name_databases, migrations.RunPython.noop),
        migrations.RunPython(doubt_earlier_links, keep_former_links),
    ]
