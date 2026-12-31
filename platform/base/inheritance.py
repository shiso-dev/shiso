"""Model inheritance (decision 0163): a higher module extends a lower module's model.

A module writes `class EnvironmentDiscovery(Extends): _inherit = "tenancy.Environment"` in its
`extensions.py`. At start `load()` puts each such class into the model's class chain, in the fixed
order of modules (dependency, then name), so `super()` is plain Python `super()`. The model's own
methods move into a layer under the extensions, so an extension overrides `save` or any other
method of the model and `super()` reaches the model's own code.

A computed field is a classmethod marked `@computed(...)`; it takes every record of the page at
once and the request (the caller's `AuthorityContext` is `authority_of(request)`), and returns
`{pk: value}`. An override of it calls `super()` as any method does. It is shown by the model API
as a read-only field, with no change to the serializer: `add_fields` adds it when the model's API
is built. It cannot be searched or sorted. Internal helpers are plain methods of the extension.
"""

import copy
import importlib
import importlib.util
import types
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.db.models.signals import post_delete, post_migrate, post_save, pre_delete
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request

from base.view_engine.xml_views import fixed_order

if TYPE_CHECKING:  # an extension is checked as a model, so `super().save()` and friends check

    class Extends(models.Model):
        _inherit: ClassVar[str]

else:

    class Extends:
        """The base of an extension class; `_inherit` names the model, `app_label.Model`."""

        _inherit: ClassVar[str]


@dataclass(frozen=True)
class Computed:
    schema: Any = None  # the OpenAPI schema of the value
    detail_only: bool = False  # shown by the detail output only, not by the list
    groups: str = ""  # who gets the field, as in the access CSV ("administrator", "perm:level")
    store: bool = False  # kept in a column of the model's table, recomputed when `depends` change
    depends: tuple[
        str, ...
    ] = ()  # dotted paths from the model, like `resources.environment.client`
    field: Any = None  # the column of a stored field
    # classmethod `(cls, request) -> Q` of the rows with a value, so a filter can find by it
    search: str = ""
    method: str = ""  # the name of the compute method (set when the extension is read)
    owner: str = ""  # the module that declares it (set when the extension is read)


def computed(
    *,
    schema: Any = None,
    detail_only: bool = False,
    groups: str = "",
    store: bool = False,
    depends: Sequence[str] = (),
    field: Any = None,
    search: str = "",
) -> Callable[[Callable[..., Any]], Any]:
    """Mark a classmethod `(cls, records, request) -> {pk: value}` as a computed field.

    A stored field (`store=True`) is a column of the model's table: its compute method is named
    `compute_<field>`, it gets `request=None` (the value is the same for every viewer), and the
    rows it touches are recomputed after a save or delete of a model in `depends`.
    """
    if store and (field is None or not depends):
        raise ImproperlyConfigured("A stored computed field needs `field` and `depends`")

    def mark(fn: Callable[..., Any]) -> Any:
        method = classmethod(fn)
        method.__computed__ = Computed(  # type: ignore[attr-defined]
            schema, detail_only, groups, store, tuple(depends), field, search
        )
        return method

    return mark


def _rebind(func: Any, cls: type) -> Any:
    """Point the `__class__` cell of a method (the zero-argument `super()`) at its new class."""
    if "__class__" not in func.__code__.co_freevars or func.__closure__ is None:
        return func
    cells = tuple(
        types.CellType(cls) if name == "__class__" else cell
        for name, cell in zip(func.__code__.co_freevars, func.__closure__, strict=True)
    )
    new = types.FunctionType(
        func.__code__,
        func.__globals__,
        func.__name__,
        func.__defaults__,
        cells,
    )
    new.__kwdefaults__ = func.__kwdefaults__
    new.__qualname__ = func.__qualname__
    new.__dict__.update(func.__dict__)
    return new


def _moved(value: Any, layer: type) -> Any | None:
    """The same method, bound to `layer`; None for what is not a method."""
    if isinstance(value, types.FunctionType):
        return _rebind(value, layer)
    if isinstance(value, property):
        return property(
            *(_rebind(f, layer) if f else None for f in (value.fget, value.fset, value.fdel))
        )
    if isinstance(value, (classmethod, staticmethod)):
        moved = type(value)(_rebind(value.__func__, layer))
        moved.__dict__.update(value.__dict__)
        return moved
    return None


def _scan(
    namespace: Mapping[str, Any], found: dict[str, Computed], where: str, owner: str = ""
) -> None:
    for name, value in namespace.items():
        spec = getattr(value, "__computed__", None)
        if isinstance(spec, Computed):
            field = name.removeprefix("compute_") if spec.store else name
            if field in found:
                raise ImproperlyConfigured(f"{where}: computed field {field!r} is declared twice")
            found[field] = replace(spec, method=name, owner=owner)


def _declares_computed(model: type[models.Model]) -> bool:
    """The model class itself has a `@computed` method (not yet moved to its own layer)."""
    return any(
        isinstance(getattr(v, "__computed__", None), Computed) for v in model.__dict__.values()
    )


def _layer_own_methods(model: type[models.Model]) -> type:
    """Move the model's own methods into a class under the extensions (once per model)."""
    if (layer := model.__dict__.get("_own_layer")) is not None:
        return layer  # type: ignore[no-any-return]
    layer = type(f"{model.__name__}Own", (object,), {"__module__": model.__module__})
    for name, value in list(model.__dict__.items()):
        if name in {"__init_subclass__", "__class_getitem__"}:
            continue
        if (moved := _moved(value, layer)) is not None:
            setattr(layer, name, moved)
            delattr(model, name)
    model.__bases__ = (layer, *model.__bases__)
    model._own_layer = layer  # type: ignore[attr-defined]
    return layer


def _dependencies(modules: Sequence[Any]) -> dict[str, set[str]]:
    """Each module with everything it depends on, directly or not."""
    direct = {m.name: set(m.manifest.get("depends", ())) for m in modules}
    result: dict[str, set[str]] = {}

    def walk(name: str) -> set[str]:
        if name not in result:
            result[name] = set()
            for dep in direct.get(name, ()):
                result[name] |= {dep, *walk(dep)}
        return result[name]

    for name in direct:
        walk(name)
    return result


def _module_of(ext: type, order: dict[str, int]) -> str:
    name = ext.__module__.split(".")[0]
    if name not in order:
        raise ImproperlyConfigured(f"{ext.__qualname__} is in {name}, which is not a module")
    return name


def _owner_of(model: type[models.Model], modules: Sequence[Any], registry: Any) -> str | None:
    """The module whose app holds the model."""
    app = registry.get_app_config(model._meta.app_label).name
    return next((m.name for m in modules if app in m.apps), None)


def _group_by_model(
    extensions: Sequence[type], modules: Sequence[Any], registry: Any, order: dict[str, int]
) -> dict[type[models.Model], list[type]]:
    """Each extended model with its extensions, checking the module may extend it."""
    depends = _dependencies(modules)
    ordered = sorted(extensions, key=lambda ext: order[_module_of(ext, order)])  # stable
    targets: dict[type[models.Model], list[type]] = {}
    for ext in ordered:
        mod, label = _module_of(ext, order), getattr(ext, "_inherit", "")
        try:
            model = registry.get_model(label)
        except (LookupError, ValueError):
            raise ImproperlyConfigured(
                f"Module {mod}: {ext.__qualname__} extends {label!r}, which is not a model"
            ) from None
        owner = _owner_of(model, modules, registry)
        if owner is not None and owner != mod and owner not in depends.get(mod, set()):
            raise ImproperlyConfigured(
                f"Module {mod}: {ext.__qualname__} extends {label}, a model of {owner}; "
                f"{mod} does not depend on {owner}"
            )
        targets.setdefault(model, []).append(ext)
    return targets


def _extend(
    model: type[models.Model],
    fresh: list[type],
    modules: Sequence[Any],
    registry: Any,
    order: dict[str, int],
) -> None:
    specs: dict[str, Computed] = dict(getattr(model, "_computed", {}))
    _scan(model.__dict__, specs, model._meta.label, _owner_of(model, modules, registry) or "")
    for ext in fresh:
        where = f"{model._meta.label} (module {_module_of(ext, order)})"
        _scan(ext.__dict__, specs, where, _module_of(ext, order))
    clash = sorted(set(specs) & {f.name for f in model._meta.get_fields()})
    if clash:
        raise ImproperlyConfigured(f"{model._meta.label}: {clash[0]!r} is already a field")
    model._computed = specs  # type: ignore[attr-defined]
    _layer_own_methods(model)
    model.__bases__ = (*reversed(fresh), *model.__bases__)  # the last extension is outermost
    for name, spec in specs.items():
        if spec.store:
            _add_column(model, name, spec, modules, registry)


def apply(extensions: Sequence[type], modules: Sequence[Any], registry: Any = apps) -> None:
    """Put each extension into its model's class chain, in the fixed order of modules."""
    order = {m.name: i for i, m in enumerate(fixed_order(modules))}
    targets = _group_by_model(extensions, modules, registry, order)
    for (
        model
    ) in registry.get_models():  # a model with a computed field of its own needs no extension
        if _declares_computed(model):
            targets.setdefault(model, [])
    for model, exts in targets.items():
        fresh = [e for e in exts if e not in model.__bases__]  # a second `load` adds nothing
        if fresh or _declares_computed(model):
            _extend(model, fresh, modules, registry, order)


def compute(
    records: Sequence[Any], request: Request | None, *names: str
) -> dict[str, dict[Any, Any]]:
    """`{field name: {pk: value}}` for the records (all of one model), one call per field."""
    if not records:
        return {name: {} for name in names}
    model = type(records[0])
    known = getattr(model, "_computed", {})
    result: dict[str, dict[Any, Any]] = {}
    for name in names:
        if name not in known:
            raise ImproperlyConfigured(f"{model._meta.label} has no computed field {name!r}")
        result[name] = getattr(model, known[name].method)(list(records), request)
    return result


def searchable(model: Any) -> dict[str, str]:
    """The computed fields a filter can find by, as `{field name: search method}`."""
    specs: dict[str, Computed] = getattr(model, "_computed", {})
    return {name: spec.search for name, spec in specs.items() if spec.search}


def once[T](request: Request | None, key: tuple[Any, ...], build: Callable[[], T]) -> T:
    """`build()` once for each `key` in one read request, for computed fields that need the same
    rows. A write reads afresh: what it computed before the save may be old."""
    if request is None or request.method != "GET":
        return build()
    found: dict[tuple[Any, ...], Any] = request.__dict__.setdefault("_once", {})
    if key not in found:
        found[key] = build()
    return cast(T, found[key])


def _add_column(
    model: type[models.Model], name: str, spec: Computed, modules: Sequence[Any], registry: Any
) -> None:
    """The column of a stored field, on the model's own table. `makemigrations` writes it into
    the declaring module's migrations (`base.migrations`), not into the model's module."""
    if any(f.name == name for f in model._meta.local_fields):
        return
    module = next(m for m in modules if m.name == spec.owner)
    config = next(c for c in registry.get_app_configs() if c.name == module.apps[0])
    column = copy.deepcopy(spec.field)
    column.extension_app = config.label  # where its migration lives
    model.add_to_class(name, column)
    _watch(model, spec)


# shortcut: a dependency that moves a row between two parents (`Resource.host`) is not followed,
# the old parent keeps its value; a test fails if any code reassigns it. Follow it if one does.
def _watch(model: type[models.Model], spec: Computed) -> None:
    """Recompute the rows of `model` that a save or delete of a dependency touches, right after
    it, in the same transaction (so the stored value commits or rolls back with the change)."""
    for path in spec.depends:
        parts, current, chain = path.split("."), model, []
        for index, part in enumerate(parts[:-1]):  # the last part is a field, not a model
            current = current._meta.get_field(part).related_model  # type: ignore[assignment]
            chain.append(("__".join(parts[: index + 1]), current))
        if not chain:  # a field of the model itself: its own saves and deletes
            chain = [("pk", model)]
        for lookup, dependency in chain:
            _connect(model, dependency, lookup)


_PENDING: dict[int, list[Any]] = {}


def _connect(model: type[models.Model], dependency: type[models.Model], lookup: str) -> None:
    def affected(instance: Any, using: str) -> list[Any]:
        found = model._default_manager.using(using).filter(
            **{lookup if lookup == "pk" else f"{lookup}__pk": instance.pk}
        )
        return list(found.values_list("pk", flat=True))

    def saved(sender: Any, instance: Any, using: str = "default", **kwargs: Any) -> None:
        recompute(model, affected(instance, using), using)

    def deleting(sender: Any, instance: Any, using: str = "default", **kwargs: Any) -> None:
        _PENDING[id(instance)] = affected(instance, using)  # the row is gone after the delete

    def deleted(sender: Any, instance: Any, using: str = "default", **kwargs: Any) -> None:
        recompute(model, _PENDING.pop(id(instance), []), using)

    key = f"stored:{model._meta.label}:{lookup}:{dependency._meta.label}"
    for signal, handler in ((post_save, saved), (pre_delete, deleting), (post_delete, deleted)):
        uid = f"{key}:{handler.__name__}"
        signal.connect(handler, sender=dependency, weak=False, dispatch_uid=uid)


def recompute(
    model: type[models.Model], pks: Iterable[Any] | None = None, using: str = "default"
) -> None:
    """Recompute every stored field of `model` for the rows `pks` (all rows if None)."""
    stored = {name: spec for name, spec in getattr(model, "_computed", {}).items() if spec.store}
    if not stored or (pks is not None and not (pks := list(pks))):
        return
    rows = model._default_manager.using(using).order_by("pk")
    if pks is not None:
        rows = rows.filter(pk__in=pks)
    for start in range(0, rows.count(), 500):  # shortcut: a chunk at a time, by position
        chunk = list(rows[start : start + 500])
        for name, spec in stored.items():
            values = getattr(model, spec.method)(chunk, None)
            for row in chunk:
                setattr(row, name, values[row.pk])
        model._default_manager.using(using).bulk_update(chunk, list(stored))


def recompute_all(**kwargs: Any) -> None:
    """After `migrate`: every stored field of every extended model, as the columns were added."""
    using = kwargs.get("using", "default")
    for model in apps.get_models():
        if "_computed" in model.__dict__:
            recompute(model, None, using)


class ComputedField(serializers.Field[Any, Any, Any, Any]):
    """A read-only field whose value comes from the computed field of the same name, computed
    for every record of the page the first time one record asks."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(read_only=True, source="*", **kwargs)

    def to_representation(self, instance: models.Model) -> Any:
        root = self.root
        many = isinstance(root, serializers.ListSerializer)
        page: Any = root.instance if many else instance
        if root.__dict__.get("_computed_for") is not page:  # a new page or record: start again
            root.__dict__["_computed_values"], root.__dict__["_computed_for"] = {}, page
        values: dict[str, dict[Any, Any]] = root.__dict__["_computed_values"]
        name = str(self.field_name)
        if name not in values:
            values.update(compute(list(page) if many else [page], self.context["request"], name))
        return values[name].get(instance.pk)


def add_fields(api: Any, registry: Any = apps) -> None:
    """Show the computed fields of the model of `api` in its serializers; idempotent."""
    try:
        model = registry.get_model(api.model)
    except LookupError:
        return  # a declared pseudo-model has no Django model to extend
    specs: dict[str, Computed] = getattr(model, "_computed", {})
    detail = api.detail_serializer
    for cls in dict.fromkeys(c for c in (api.list_serializer, detail, api.write_serializer) if c):
        for name, spec in specs.items():
            if spec.store:  # a column: a read-only model field of the serializer
                meta = cls.Meta
                if name not in meta.fields:
                    cls.Meta = type(
                        "Meta",
                        (meta,),
                        {
                            "fields": [*meta.fields, name],
                            "read_only_fields": [*getattr(meta, "read_only_fields", ()), name],
                        },
                    )
                continue
            if spec.detail_only and (cls is api.list_serializer or cls is not detail):
                continue
            if name in cls._declared_fields:
                continue
            field_class = extend_schema_field(spec.schema)(type(name, (ComputedField,), {}))
            cls._declared_fields = {**cls._declared_fields, name: field_class()}
            meta = getattr(cls, "Meta", None)
            if meta is not None and isinstance(getattr(meta, "fields", None), (list, tuple)):
                cls.Meta = type("Meta", (meta,), {"fields": [*meta.fields, name]})


def extension_actions(label: str, registry: Any = apps) -> list[Any]:
    """The record actions (`ModelAction`) that the extensions of a model declare in
    `record_actions`."""
    try:
        model = registry.get_model(label)
    except LookupError:
        return []  # a declared pseudo-model has no Django model to extend
    classes = model.__mro__
    if model._meta.proxy:  # another screen on the same rows: only what extends the proxy itself
        own = [c for c in classes if vars(c).get("_inherit") == model._meta.label]
        classes = tuple(base for extension in own for base in extension.__mro__)
    return [a for cls in classes for a in vars(cls).get("record_actions", ())]


def _extensions_of(module: Any) -> list[type]:
    """The extension classes defined in `<module>.extensions`, in the order they are written."""
    name = f"{module.name}.extensions"
    if importlib.util.find_spec(name) is None:
        return []
    source = importlib.import_module(name)
    return [
        value
        for value in vars(source).values()
        if isinstance(value, type) and issubclass(value, Extends) and value.__module__ == name
    ]


def load(modules: Iterable[Any]) -> None:
    """At app ready: extend the models, then show the new fields in the APIs built so far."""
    from base.view_engine.model_api import add_actions
    from base.view_engine.registry import VIEWSETS

    modules = list(modules)
    post_migrate.connect(
        recompute_all, sender=apps.get_app_config("accounts"), dispatch_uid="recompute_stored"
    )
    apply([ext for module in modules for ext in _extensions_of(module)], modules)
    for viewset in VIEWSETS.values():
        add_fields(viewset.api)
        add_actions(viewset)
