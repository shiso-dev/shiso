"""Access rows and record rules from files (decisions 0161 and 0164).

`security/ir.model.access.csv` says who may read, write, create and delete a model; `<record
model="ir.rule">` gives the rows a person may see as an Odoo `domain_force`, read as data and
never evaluated. Both are read at start from the manifest `data` key and kept in memory. Every
refusal names `module/path:line`. The formats are described in `docs/design/xml-views.md`.

A model the generic API serves with no row gives no access, as in Odoo. A rule that
depends on a record's state stays a Python check on the model API; it runs after the rows.
"""

import ast
import csv
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache, reduce
from operator import or_
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db.models import Q, QuerySet

from base.accounts import action_reasons as reasons
from base.accounts.authority import TARGET_MODELS, at_least, covers_targets
from base.accounts.level_sets import LEVELS
from base.accounts.models import ADMINISTRATOR
from base.view_engine import domains, xml_views

ACCESS_FILE = "ir.model.access.csv"
RULE_MODEL = "ir.rule"
# The person-based values a domain_force may name (decision 0164, point 2).
VALUES = (
    "user_id",
    "client_ids",
    "project_ids",
    "environment_ids",
    "granted_client_ids",
    "granted_project_ids",
)
EVERYONE = "user"  # a rule group: every signed-in person, like Odoo's base.group_user
EVERYWHERE = "everywhere"  # a "who" without a level: where the person reaches, not what they may do
COLUMNS = (
    "id",
    "name",
    "model_id:id",
    "permission",
    "level",
    "perm_read",
    "perm_write",
    "perm_create",
    "perm_unlink",
)
OPERATIONS = ("read", "write", "create", "unlink")
EVERY_ROW: tuple[list[Any], ...] = ([], [[1, "=", 1]])  # the domains that hold every row


@dataclass(frozen=True)
class Row:
    where: str  # "module/path:line"
    id: str
    model: str
    permission: str  # "", "administrator", "everywhere" or a permission name
    level: str  # the minimum level of a permission name, else ""
    flags: frozenset[str]  # the operations this row grants


@dataclass(frozen=True)
class Named:
    """One of `VALUES` in a parsed `domain_force`, replaced by the person's own when it is used."""

    name: str


@dataclass(frozen=True)
class Rule:
    where: str
    id: str
    model: str
    groups: tuple[tuple[str, str], ...]  # "who" values; empty: a global rule
    domain: list[Any]  # with `Named` values


def canonical(model: str) -> str:
    """`tenancy.client` and `tenancy.Client` are one model; the key is `app_label.ClassName`."""
    found = apps.get_model(model)
    return f"{found._meta.app_label}.{found.__name__}"


@lru_cache(maxsize=1)
def model_ids() -> dict[str, str]:
    """`<module>.model_<app>_<model>` for every model of every module, as Odoo makes `ir.model`
    external IDs. Computed from the app registry, not stored in `ExternalId`."""
    ids: dict[str, str] = {}
    for module in settings.SHISO_MODULES:
        for path in module.apps:
            config = next(c for c in apps.get_app_configs() if c.name == path)
            for model in config.get_models():
                key = f"{module.name}.model_{config.label}_{model._meta.model_name}"
                ids[key] = f"{config.label}.{model.__name__}"
    return ids


def who_passes(permission: str, level: str, ctx: Any) -> bool:
    """The one "who" check: a CSV row and a menu item's `groups` both ask it."""
    if ctx.user_id is None:
        return False
    if permission == "":
        return True  # every signed-in person
    if permission == ADMINISTRATOR:
        return bool(ctx.is_administrator)
    if permission == EVERYWHERE:
        return bool(ctx.everywhere)
    return bool(ctx.holds(permission, level))


def who_error(permission: str, level: str) -> str | None:
    """Why a "who" value (the `permission` and `level` columns) is not allowed, or None."""
    if permission in ("", ADMINISTRATOR, EVERYWHERE):
        if level:
            what = permission or "no permission"
            return f"a level needs a permission name, not {what}"
    elif permission not in LEVELS:
        return f"unknown permission {permission!r}"
    elif not level:
        return f"permission {permission!r} needs a minimum level"
    elif level not in LEVELS[permission] - {"none"}:
        return f"permission {permission!r} has no level {level!r}"
    return None


class Access:
    def __init__(self) -> None:
        self.rows: dict[str, list[Row]] = {}
        self.rules: dict[str, list[Rule]] = {}

    def refusal(self, model: str, operation: str, ctx: Any) -> str | None:
        """The reason `ctx` may not do `operation` on `model`, or None. No row, no access."""
        rows = [row for row in self.rows.get(canonical(model), ()) if operation in row.flags]
        if any(who_passes(row.permission, row.level, ctx) for row in rows):
            return None
        if rows and all(row.permission == ADMINISTRATOR for row in rows):
            return reasons.ADMINISTRATOR
        return reasons.not_allowed(operation, model)

    def line_refusal(self, model: str, operation: str, ctx: Any, record: Any) -> str | None:
        """For a write or delete of a record of a client that only a named permission opens: one
        access line must give it and cover the record. `refusal` has passed. An open row stays
        open, and a model with no record rule belongs to no client."""
        key = canonical(model)
        if record is None or operation not in ("write", "unlink") or not self.rules.get(key):
            return None
        rows = (row for row in self.rows.get(key, ()) if operation in row.flags)
        if any(
            row.permission not in LEVELS and who_passes(row.permission, row.level, ctx)
            for row in rows
        ):
            return None
        return None if may_write(ctx, record, operation) else reasons.not_allowed(operation, model)

    def scoped(self, model: str, ctx: Any) -> QuerySet[Any]:
        """The rows `ctx` may see, as in Odoo: every global rule narrows (AND); the group rules
        of the person's groups widen each other (OR); the two results are ANDed. A person in none
        of the groups gets the global result."""
        key = canonical(model)
        if ctx.user_id is None:
            nobody: QuerySet[Any] = apps.get_model(key)._default_manager.none()
            return nobody  # nobody is signed in
        rules = self.rules.get(key, ())
        found = Q()
        for rule in (r for r in rules if not r.groups):
            found &= rule_q(rule, ctx)
        mine = [r for r in rules if r.groups and any(who_passes(*g, ctx) for g in r.groups)]
        # One rule of every row makes their OR every row, as in Odoo: the others are not built.
        if mine and not any(r.domain in EVERY_ROW for r in mine):
            found &= reduce(or_, (rule_q(r, ctx) for r in mine))
        queryset: QuerySet[Any] = apps.get_model(key)._default_manager.filter(found)
        return queryset.order_by("pk")


def owner_of(record: Any) -> Any:
    """The record whose grants count for this one: itself, or what `chatter_of` names."""
    field = getattr(record, "chatter_of", "")
    return getattr(record, field) if field else record


def covered(held: Any, record: Any) -> bool:
    """True if the grants `held` was built from reach the record itself. The client or project a
    person sees only as the parent of an assigned environment is read, not covered."""
    record = owner_of(record)
    if held.everywhere:
        return True
    for name, model in TARGET_MODELS.items():
        if isinstance(record, model):
            return covers_targets(held, [{"type": name, "id": record.pk}])
    return load().scoped(record._meta.label, held).filter(pk=record.pk).exists()


def may_write(ctx: Any, record: Any, operation: str = "write") -> bool:
    """Write access to this record: a grant that gives the model's write row must itself cover the
    record, so writing for one client changes nothing at another's. A row for everyone makes nobody
    a manager, except who reaches everything."""
    rows = [r for r in load().rows.get(record._meta.label, ()) if operation in r.flags]
    for row in rows:
        if not row.permission:
            continue
        held = ctx
        if row.permission in LEVELS:
            held = ctx.holding(row.permission, at_least(row.level))
        if who_passes(row.permission, row.level, held) and covered(held, record):
            return True
    return bool(ctx.everywhere) and any(not row.permission for row in rows)


def bind(value: Any, ctx: Any) -> Any:
    """A parsed `domain_force` with the person's own values in place of the named ones."""
    if isinstance(value, list):
        return [bind(item, ctx) for item in value]
    if not isinstance(value, Named):
        return value
    own = getattr(ctx, value.name)
    return own if value.name == "user_id" else sorted(own)


def rule_q(rule: Rule, ctx: Any) -> Q:
    found = domains.to_q(bind(rule.domain, ctx), None, apps.get_model(rule.model))
    return found if found else Q(pk__isnull=False)  # an empty domain is every row


def refuse(where: str, message: str) -> ImproperlyConfigured:
    return ImproperlyConfigured(f"{where}: {message}")


def csv_rows(module: Any, rel: str) -> Iterator[tuple[str, dict[str, str]]]:
    """Each row of an access file as written, with its place; nothing is looked up."""
    label = f"{module.name}/{rel}"
    if rel.rsplit("/", 1)[-1] != ACCESS_FILE:
        raise refuse(f"{label}:1", f"only {ACCESS_FILE} is read as a CSV data file")
    with (module.path / rel).open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            raise refuse(f"{label}:1", "the file is empty")
        if bad := [c for c in header if c not in COLUMNS]:
            raise refuse(f"{label}:1", f"unknown column {bad[0]!r}")
        if missing := [c for c in COLUMNS if c not in header]:
            raise refuse(f"{label}:1", f"missing column {missing[0]!r}")
        for values in reader:
            if not values:
                continue
            where = f"{label}:{reader.line_num}"
            if len(values) != len(header):
                raise refuse(where, f"expected {len(header)} values, found {len(values)}")
            yield where, dict(zip(header, values, strict=True))


def read_rows(access: Access, module: Any, rel: str, seen: set[tuple[str, str]]) -> None:
    for where, row in csv_rows(module, rel):
        add_row(access, module, where, row, seen)


def models_named(module: Any) -> tuple[Counter[str], Counter[str]]:
    """How many access rows and record rules the module has for each model, by the external ID
    they are written with: a module that is not loaded has models nobody can look up."""
    rows: Counter[str] = Counter()
    rules: Counter[str] = Counter()
    for rel in module.manifest.get("data", ()):
        if rel.endswith(".csv"):
            rows.update(row["model_id:id"].strip() for _, row in csv_rows(module, rel))
    for rel, path in xml_views.data_files(module):
        for el in xml_views.records(xml_views.parsed(module, rel, path)):
            if el.tag == "record" and el.get("model") == RULE_MODEL:
                rules[rule_fields(el)["model_id"].get("ref", "")] += 1
    return rows, rules


def add_row(
    access: Access, module: Any, where: str, row: dict[str, str], seen: set[tuple[str, str]]
) -> None:
    ident = row["id"].strip()
    if not ident:
        raise refuse(where, "a row needs an id")
    if (module.name, ident) in seen:
        raise refuse(where, f"duplicate row id {ident!r}")
    seen.add((module.name, ident))
    given = row["model_id:id"].strip()
    if given not in model_ids():
        try:
            canonical(given)
        except (LookupError, ValueError):
            raise refuse(where, f"unknown model {given!r}") from None
        want = next(key for key, value in model_ids().items() if value == canonical(given))
        raise refuse(where, f"name the model by its external ID, {want!r}, not {given!r}")
    model = model_ids()[given]
    permission, level = row["permission"].strip(), row["level"].strip()
    if error := who_error(permission, level):
        raise refuse(where, error)
    flags = set()
    for operation in OPERATIONS:
        value = row[f"perm_{operation}"].strip()
        if value not in ("0", "1"):
            raise refuse(where, f"perm_{operation} must be 0 or 1, not {value!r}")
        if value == "1":
            flags.add(operation)
    access.rows.setdefault(model, []).append(
        Row(where, ident, model, permission, level, frozenset(flags))
    )


LITERALS = (str, int, float, bool, type(None))


def literal(node: ast.expr, where: str) -> Any:
    """One node of a `domain_force`: a list, a tuple, a literal or a named value, nothing else."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return [literal(item, where) for item in node.elts]
    if isinstance(node, ast.Constant) and isinstance(node.value, LITERALS):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in VALUES:
            raise refuse(where, f"unknown name {node.id!r}; the values are {', '.join(VALUES)}")
        return Named(node.id)
    raise refuse(where, f"{type(node).__name__} is not allowed in a domain_force")


def parse_domain_force(text: str, where: str, model: str) -> list[Any]:
    """The domain a `domain_force` text gives, checked against `model`; nothing is evaluated."""
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise refuse(where, f"domain_force is not a domain: {exc.msg}") from None
    domain = literal(tree.body, where)
    if not isinstance(domain, list):
        raise refuse(where, "domain_force must be a list")
    try:
        check_fields(domains.parse(bind_dummy(domain)), apps.get_model(model))
    except ValueError as exc:
        raise refuse(where, str(exc)) from None
    return domain


def bind_dummy(value: Any) -> Any:
    """Named values stood in by ones of the right shape, to check the domain's form."""
    if isinstance(value, list):
        return [bind_dummy(item) for item in value]
    if isinstance(value, Named):
        return 0 if value.name == "user_id" else []
    return value


def check_fields(tree: Any, model: Any) -> None:
    """Every field of a parsed domain exists on `model` (dotted paths and `any` follow the
    relations)."""
    if tree[0] in ("&", "|"):
        check_fields(tree[1], model)
        check_fields(tree[2], model)
    elif tree[0] == "!":
        check_fields(tree[1], model)
    elif tree[0] == "leaf":
        _, name, operator, value = tree
        here = model
        for part in name.split("."):
            try:
                here = here._meta.get_field(part).related_model
            except FieldDoesNotExist:
                raise ValueError(f"unknown field {name!r} on {model.__name__}") from None
        if operator in ("any", "not any"):
            check_fields(value, here)


def who_of(groups: str, where: str) -> tuple[tuple[str, str], ...]:
    """A rule's `groups`: blank is a global rule; else `user`, `administrator`, `everywhere` or
    `permission:level`, separated by commas."""
    result = []
    for item in (g.strip() for g in groups.split(",") if g.strip()):
        permission, _, level = ("" if item == EVERYONE else item).partition(":")
        if error := who_error(permission, level):
            raise refuse(where, f"groups: {error}")
        result.append((permission, level))
    return tuple(result)


def rule_fields(el: Any) -> dict[str, Any]:
    allowed = {"name", "model_id", "domain_force", "groups"}
    found: dict[str, Any] = {}
    for child in el:
        name = child.get("name")
        if child.tag != "field" or name not in allowed or name in found:
            raise xml_views.fail(child, f"unknown or repeated field {name!r} on {RULE_MODEL}")
        found[name] = child
    if missing := sorted(allowed - {"groups"} - set(found)):
        raise xml_views.fail(el, f"a rule needs the field {missing[0]!r}")
    return found


def read_rule(access: Access, el: Any) -> None:
    unknown = set(el.attrib) - {"id", "model", "noupdate", xml_views.SRC}
    if unknown or not el.get("id"):
        raise xml_views.fail(el, "a rule needs an id and takes no other attribute")
    found = rule_fields(el)
    ref = found["model_id"].get("ref", "")
    if ref not in model_ids():
        raise xml_views.fail(found["model_id"], f"model_id must ref a model, not {ref!r}")
    model = model_ids()[ref]
    where = xml_views.where(found["domain_force"])
    domain = parse_domain_force(found["domain_force"].text or "", where, model)
    groups = who_of(found["groups"].text or "" if "groups" in found else "", where)
    access.rules.setdefault(model, []).append(
        Rule(xml_views.where(el), el.get("id"), model, groups, domain)
    )


def read_rules(access: Access, module: Any, rel: str, path: Any) -> None:
    for el in xml_views.records(xml_views.parsed(module, rel, path)):
        if el.tag == "record" and el.get("model") == RULE_MODEL:
            read_rule(access, el)


def build(modules: Sequence[Any]) -> Access:
    access = Access()
    seen: set[tuple[str, str]] = set()
    for module in xml_views.fixed_order(modules):
        for rel in module.manifest.get("data", ()):
            path = module.path / rel
            if not path.is_file():
                raise ImproperlyConfigured(
                    f"Module {module.name}: data file {rel!r} does not exist"
                )
            if rel.endswith(".csv"):
                read_rows(access, module, rel, seen)
            elif rel.endswith(".xml"):
                read_rules(access, module, rel, path)
    return access


@lru_cache(maxsize=1)
def load() -> Access:
    return build(settings.SHISO_MODULES)


def clear() -> None:
    load.cache_clear()
    model_ids.cache_clear()
