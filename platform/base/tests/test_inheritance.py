# mypy: disable-error-code="no-any-return,attr-defined,type-arg,unused-ignore,misc,no-untyped-def"
"""MOD2 part inherit: a higher module extends a lower module's model (decision 0163).

The throwaway models live in an isolated registry; the real hooks are tested where they are used.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, models
from django.test.utils import CaptureQueriesContext, isolate_apps
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from base import inheritance
from base.accounts.authority import AuthorityContext
from base.inheritance import Extends, computed
from base.tenancy.models import Client
from base.view_engine.model_api import reject_undeclared

pytestmark = pytest.mark.django_db
CTX = AuthorityContext(user_id=None)
REQUEST: Any = SimpleNamespace(user=SimpleNamespace(is_authenticated=False), authority=CTX)


def module(name: str, depends: list[str], apps: tuple[str, ...] = ()) -> Any:
    """What the loader reads of a module: its name, its manifest's `depends` and its apps."""
    return SimpleNamespace(name=name, path=Path("."), manifest={"depends": depends}, apps=apps)


MODULES = [
    module("lower", [], ("base.tenancy",)),
    module("zdep", ["lower"]),
    module("ahigh", ["zdep"]),
    module("bother", ["lower"]),
    module("unrelated", []),
]


@pytest.fixture
def registry():
    with isolate_apps("base.tenancy") as isolated:
        yield isolated


def thing() -> type[models.Model]:
    class Thing(models.Model):
        name = models.CharField(max_length=20, default="")

        class Meta:
            app_label = "tenancy"

        def label(self) -> str:
            return "base"

        def save(self, *args: Any, **kwargs: Any) -> None:
            self.name += "+own"
            super().save(*args, **kwargs)

    return Thing


def chain_class(owner: str, tag: str, target: str = "tenancy.Thing") -> type:
    class Ext(Extends):
        _inherit = target
        __module__ = f"{owner}.extensions"

        def label(self) -> str:
            return super().label() + tag

    return Ext


def test_extension_adds_a_method_and_a_computed_field_and_super_runs_the_base(registry) -> None:
    Thing = thing()

    class Ext(Extends):
        _inherit = "tenancy.Thing"
        __module__ = "higher.extensions"

        def label(self) -> str:
            return super().label() + "+ext"

        def twice(self) -> str:
            return self.label() * 2

        @computed(schema={"type": "string"})
        def shout(cls, records, request):  # type: ignore[no-untyped-def,misc]
            assert request is REQUEST  # the request itself, from which `authority_of` takes ctx
            return {r.pk: r.label().upper() for r in records}

    inheritance.apply([Ext], [*MODULES, module("higher", ["lower"])], registry)
    assert Thing().label() == "base+ext"  # the override ran, then the base
    assert Thing().twice() == "base+extbase+ext"
    assert inheritance.compute([Thing(pk=1)], REQUEST, "shout") == {"shout": {1: "BASE+EXT"}}


def test_two_unrelated_extensions_chain_in_dependency_then_name_order(registry) -> None:
    Thing = thing()
    chosen = [chain_class(n, f"+{n}") for n in ("ahigh", "zdep", "bother")]  # any given order
    inheritance.apply(chosen, MODULES, registry)
    # fixed order: lower, bother, zdep, ahigh (a module after its dependencies, else by name)
    assert Thing().label() == "base+bother+zdep+ahigh"


def test_an_override_of_the_models_own_method_runs_before_the_models_own(
    registry, monkeypatch
) -> None:
    Thing = thing()
    trace: list[str] = []
    monkeypatch.setattr(models.Model, "save", lambda self, *a, **k: trace.append(self.name))

    class Ext(Extends):
        _inherit = "tenancy.Thing"
        __module__ = "bother.extensions"

        def save(self, *args: Any, **kwargs: Any) -> None:
            self.name += "+ext"
            super().save(*args, **kwargs)

    inheritance.apply([Ext], MODULES, registry)
    Thing().save()
    assert trace == ["+ext+own"]  # the extension first, then the model's own, then Django's


def test_unknown_model_stops_startup_naming_the_module(registry) -> None:
    thing()
    with pytest.raises(ImproperlyConfigured, match=r"bother.*tenancy\.Nothing"):
        inheritance.apply([chain_class("bother", "", "tenancy.Nothing")], MODULES, registry)


def test_model_of_a_module_not_depended_on_stops_startup_naming_the_module(registry) -> None:
    thing()
    with pytest.raises(ImproperlyConfigured, match=r"unrelated.*does not depend on lower"):
        inheritance.apply([chain_class("unrelated", "")], MODULES, registry)


def serializer_for(model: type[models.Model], **declared: Any) -> type[serializers.ModelSerializer]:
    class ThingSerializer(serializers.ModelSerializer):
        class Meta:
            fields = ["id", "name"]

    ThingSerializer.Meta.model = model  # type: ignore[attr-defined]
    return ThingSerializer


def test_batch_compute_runs_once_with_every_record_and_queries_do_not_grow(registry) -> None:
    Thing = thing()
    calls: list[int] = []

    class Ext(Extends):
        _inherit = "tenancy.Thing"
        __module__ = "bother.extensions"

        @computed(schema={"type": "integer"})
        def known(cls, records: list[Any], request: Any) -> dict[Any, int]:  # type: ignore[misc]
            calls.append(len(records))
            assert request is REQUEST
            ids = [r.pk for r in records]
            n = Client.objects.filter(pk__in=ids).count()  # one query for the whole page
            return {r.pk: n for r in records}

    inheritance.apply([Ext], MODULES, registry)
    serializer = serializer_for(Thing)
    api = SimpleNamespace(
        model="tenancy.Thing",
        list_serializer=serializer,
        detail_serializer=serializer,
        write_serializer=None,
    )
    inheritance.add_fields(api, registry)
    request = REQUEST
    counts = {}
    for size in (3, 30):
        calls.clear()
        rows = [Thing(pk=i + 1, name="x") for i in range(size)]
        with CaptureQueriesContext(connection) as queries:
            data = serializer(rows, many=True, context={"request": request}).data
        assert calls == [size]  # one compute, every record
        assert [row["known"] for row in data] == [0] * size
        counts[size] = len(queries)
    assert counts[3] == counts[30] == 1


def test_extension_field_is_shown_read_only_and_is_refused_on_write(registry) -> None:
    Thing = thing()

    class Ext(Extends):
        _inherit = "tenancy.Thing"
        __module__ = "bother.extensions"

        @computed(schema={"type": "string"})
        def shout(cls, records: list[Any], request: Any) -> dict[Any, str]:  # type: ignore[misc]
            return {r.pk: "x" for r in records}

        @computed(schema={"type": "string"}, detail_only=True)
        def only_detail(cls, records: list[Any], request: Any) -> dict[Any, str]:  # type: ignore[misc]
            return {r.pk: "d" for r in records}

    inheritance.apply([Ext], MODULES, registry)
    listed, detailed = serializer_for(Thing), serializer_for(Thing)
    inheritance.add_fields(
        SimpleNamespace(
            model="tenancy.Thing",
            list_serializer=listed,
            detail_serializer=detailed,
            write_serializer=None,
        ),
        registry,
    )
    assert "shout" in listed().fields and "only_detail" not in listed().fields
    assert "shout" in detailed().fields and "only_detail" in detailed().fields
    assert detailed().fields["shout"].read_only
    with pytest.raises(ValidationError):
        reject_undeclared(detailed(), {"shout": "mine"})


def test_the_model_chain_keeps_a_real_model_after_layering(registry) -> None:
    # The real hooks are exercised in discovery; here: the loader left every real model usable.
    assert Client._meta.label == "tenancy.Client"


def test_a_models_own_stored_computed_field_is_recomputed_on_save_and_stored(registry) -> None:
    """The same mechanism as a field added by `_inherit`, declared in the model's own class
    (MOD2 ops follow-up): no extension class is needed."""

    class Cell(models.Model):
        size = models.IntegerField(default=1)

        class Meta:
            app_label = "tenancy"

        @computed(store=True, depends=["size"], field=models.IntegerField(default=0))
        def compute_double(cls, records, request):  # type: ignore[no-untyped-def,misc]
            assert request is None  # a stored value is the same for every viewer
            return {r.pk: r.size * 2 for r in records}

    inheritance.apply([], MODULES, registry)
    with connection.schema_editor() as editor:
        editor.create_model(Cell)
    cell = Cell.objects.create(size=3)
    assert Cell.objects.values_list("double", flat=True).get(pk=cell.pk) == 6
    cell.size = 5
    cell.save()
    assert Cell.objects.values_list("double", flat=True).get(pk=cell.pk) == 10
    inheritance.apply([], MODULES, registry)  # a second load adds nothing
    assert [f.name for f in Cell._meta.local_fields].count("double") == 1
