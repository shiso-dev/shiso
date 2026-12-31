"""MOD2 part 2b-access: who may do what on every `fleet` and `discovery` model, as answered today.

`tests/data/access_fleet_discovery.json` was taken from the Python `create=`, `edit=`, `delete=`
and `read=` checks before the access rows existed (`SHISO_WRITE_SNAPSHOT=1` rewrites it), for the
six people of the record-rule snapshot and one who may only add servers: the `allows()` answers,
action checks, route statuses with
their refusal texts, the menu and the views API's "may open" answer for every model.
"""

from pathlib import Path
from typing import Any

from django.db import transaction
from django.urls import get_resolver

from base.accounts.authority import AuthorityContext
from base.tests.invitations_grants_helpers import api_as
from base.view_engine.registry import VIEWSETS, declarations
from server_config.services import replace_key
from tests import rules_world

FILE = Path(__file__).parent / "data" / "access_fleet_discovery.json"
MODELS = (
    "agents.Host", "operations.Operation",
    "discovery.Scan", "discovery.Resource", "discovery.Relation", "discovery.DriftProposal",
    "discovery.Candidate",
)  # fmt: skip


def samples(built: Any) -> dict[str, Any]:
    from discovery.models import DriftProposal, Relation, Resource, Scan
    from fleet.agents.models import Host

    return {
        "agents.Host": Host.objects.get(name="h1"),
        "operations.Operation": built.ops["client-a"],
        "discovery.Scan": Scan.objects.get(),
        "discovery.Resource": Resource.objects.get(name="db-a"),
        "discovery.Relation": Relation.objects.order_by("id").first(),
        "discovery.DriftProposal": DriftProposal.objects.order_by("id").first(),
        "discovery.Candidate": built.free,
    }


def outcome(response: Any) -> Any:
    """The status, and for a refusal the text the person is shown."""
    if response.status_code < 400:
        return response.status_code
    body = response.json() if response["Content-Type"].startswith("application/json") else {}
    return [response.status_code, body.get("detail") or sorted(body)]


def probe(call: Any) -> Any:
    """Run a write and roll it back, so no probe changes what the next one sees."""
    with transaction.atomic():
        result = call()
        transaction.set_rollback(True)
    return result


def action_checks(declared: Any, ctx: AuthorityContext, obj: Any) -> dict[str, Any]:
    result = {}
    for item in declared.actions:
        try:
            result[item.key] = item.check(ctx, obj if item.detail else None)
        except Exception as exc:  # a check that needs more than this world gives: still a fact
            result[item.key] = f"raises {type(exc).__name__}"
    return result


def model_answers(user: Any, model: str, obj: Any) -> dict[str, Any]:
    declared = VIEWSETS[model].api
    ctx = AuthorityContext.for_user(user, declared.capability)
    api = api_as(user)
    api.raise_request_exception = False  # a permitted action of this thin world may fail inside
    base = f"/api/v1/models/{declared.slug}"
    http: dict[str, Any] = {"list": outcome(api.get(f"{base}/"))}
    http["create"] = probe(lambda: outcome(api.post(f"{base}/", {}, format="json")))
    http["detail"] = outcome(api.get(f"{base}/{obj.pk}"))
    http["edit"] = probe(lambda: outcome(api.patch(f"{base}/{obj.pk}", {}, format="json")))
    for item in declared.actions:
        url = f"{base}/{obj.pk}/actions/{item.key}" if item.detail else f"{base}/actions/{item.key}"
        send = api.get if item.method == "get" else lambda u: api.post(u, {}, format="json")
        http[f"action:{item.key}"] = probe(lambda s=send, u=url: outcome(s(u)))
    http["delete"] = probe(lambda: outcome(api.delete(f"{base}/{obj.pk}")))
    return {
        "allows": {
            "read": declared.read(ctx, None) if declared.read else None,
            "create": declared.create(ctx, None),
            "edit": declared.edit(ctx, obj),
            "delete": declared.delete(ctx, obj),
        },
        "actions": action_checks(declared, ctx, obj),
        "http": http,
    }


def may_open(api: Any) -> dict[str, Any]:
    """The views API's answer for every declared model."""
    return {
        model: api.get(f"/api/v1/views/{model}").status_code for model in sorted(declarations())
    }


def adder(world: Any) -> Any:
    """Raised `add_servers` by a person override, but may not run scans: adds, never reads."""
    from base.accounts.models import Grant, PersonCapability, Role
    from base.tests.invitations_grants_helpers import make_user

    user = make_user("snap-adder")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    PersonCapability.objects.create(user=user, capability="add_servers", level="all")
    return user


def access_snapshot(world: Any) -> dict[str, Any]:
    replace_key()  # an earlier test's flush takes the migration's key: the answers must not differ
    who = rules_world.people(world)
    built = rules_world.build(world, who)
    who["adder"] = adder(world)
    list(get_resolver().url_patterns)  # the routes fill VIEWSETS
    objects = samples(built)
    result: dict[str, Any] = {}
    for name, user in who.items():
        api = api_as(user)
        result[name] = {
            "models": {model: model_answers(user, model, objects[model]) for model in MODELS},
            "menu": api.get("/api/v1/navigation?version=2").json(),
            "may_open": may_open(api),
        }
    return result
