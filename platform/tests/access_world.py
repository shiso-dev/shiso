"""Who may do what, as stored: nobody gains or loses a right unnoticed (decision 121).

CHANGING A STORED ANSWER ON PURPOSE (`data/rights_*.json`, locked like this module)
1. Who: the test author of the packet, never its builder; the coordinator relocks.
2. A difference that a decision already names is in `ALLOWED` below; nothing is re-recorded.
3. A new one: name the decision, add one narrow function to `ALLOWED` (which person, model, action,
   from what to what), or re-record that group on GitHub with `SHISO_WRITE_SNAPSHOT=1`.
4. A new model, action or kind of operation needs a sample row first, then re-recording.
5. The reviewer reads the diff of `rights_*.json`: every changed line (model, record, action,
   answer, people) is named by the decision, and no refusal became "done" beside it.
6. `rights_*_texts.json` holds the words of refusals; a change there only warns.

The first snapshot here, MOD2 part 2b-access: every `fleet` and `discovery` model.

`tests/data/access_fleet_discovery.json` was taken from the Python `create=`, `edit=`, `delete=`
and `read=` checks before the access rows existed (`SHISO_WRITE_SNAPSHOT=1` rewrites it), for the
six people of the record-rule snapshot and one who may only add servers: the `allows()` answers,
action checks, route statuses with
their refusal texts, the menu and the views API's "may open" answer for every model.
"""

import cProfile
import io
import json
import os
import pstats
import re
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from inspect import isfunction
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.core.cache import cache
from django.db import connection, transaction
from django.urls import get_resolver

from base.accounts.authority import AuthorityContext
from base.audit.models import ServerError
from base.configuration.models import Setting
from base.tests.invitations_grants_helpers import api_as
from base.view_engine.registry import VIEWSETS, declarations
from fleet.agents.models import Host
from fleet.operations.actions import ACTIONS
from monitoring.recipients import recipients_for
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


# Who may do what today (decision 121). Each `test_rights_of_today_*.py` writes down one group of
# models and places for every person of `rules_world.everyone`: status codes and what is seen in
# `data/rights_<group>.json` (strict), the words of a refusal in `data/rights_<group>_texts.json`.
# `SHISO_WRITE_SNAPSHOT=1` writes both; only the coordinator does that for the answers.

GROUPS = {
    "people": (
        "accounts.User", "accounts.Grant", "accounts.Invitation", "accounts.ServiceAccount",
        "accounts.Role", "accounts.ApiToken", "accounts.SavedFilter", "audit.AuditEvent",
        "backup_storage.Destination", "configuration.Setting", "mail_server.MailServer",
        "modules.Module", "vault.Secret", "mail.Notification",
    ),
    "inventory": (
        "tenancy.Client", "tenancy.Project", "tenancy.Environment", "agents.Host",
        "discovery.Scan", "discovery.Resource", "discovery.Relation", "discovery.DriftProposal",
        "discovery.Candidate", "backup.Backup", "source.Repository", "source.Branch",
        "source.Commit", "source.EnvironmentBranch", "deploy.Deployment",
    ),
    "operations": (
        "operations.Operation", "monitoring.AlertRule", "monitoring.MaintenanceWindow",
        "monitoring.AlertMute", "monitoring.Incident", "monitoring.Channel",
        "monitoring.AlertRecipient", "monitoring.Delivery",
    ),
}  # fmt: skip
# What a list wants to be told before it answers.
LIST_ARGUMENTS = {"accounts.SavedFilter": "&model=tenancy.client"}
WRITE_ANSWERS = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))
DATA = Path(__file__).parent / "data"


def scrub(text: str) -> str:
    """Without the numbers that differ from run to run (ids), but with names such as A1."""
    return re.sub(r"(?<![A-Za-z0-9])\d+", "#", text)


class Taken:
    """The answers and texts of one group: (model or place, record, what) -> person -> value."""

    def __init__(self) -> None:
        self.answers: dict[str, dict[str, Any]] = {}
        self.texts: dict[str, dict[str, str]] = {}
        self.person = ""
        self.errors: list[str] = []
        self.sent = 0
        self.queries = 0
        # what was asked -> [requests, seconds, queries]; with a profile of one person, to see where
        # a slow run goes
        self.spent: dict[str, list[float]] = {}
        self.profile = cProfile.Profile()

    def put(self, key: str, value: Any) -> None:
        self.answers.setdefault(key, {})[self.person] = value

    def response(self, key: str, response: Any, value: Any = None) -> Any:
        status = response.status_code
        self.put(key, status if value is None or status >= 300 else [status, value])
        # a list refused for what was sent says nothing about which rows the person sees
        if status >= 500 or status == 429 or (status == 400 and key.endswith(" | list")):
            self.errors.append(f"{self.person} | {key}: {status}")
        elif status >= 400:
            body = json_of(response)
            if isinstance(body, dict):
                body = body.get("detail") or body
            if body is not None:
                self.texts.setdefault(key, {})[self.person] = scrub(
                    json.dumps(body, sort_keys=True)
                )
        return response

    def call(self, key: str, api: Any, method: str, url: str, body: Any = None,
             value: Any = None) -> Any:  # fmt: skip
        """One request, rolled back: no probe changes what the next one sees."""
        self.sent += 1
        start, queries = time.perf_counter(), self.queries
        with transaction.atomic():
            if method == "get":
                response = api.get(url)
            else:
                response = getattr(api, method)(
                    url, body or {}, format="json", HTTP_IDEMPOTENCY_KEY=f"rights-{self.sent}"
                )
            self.response(
                key, response, value(response) if value and response.status_code < 300 else None
            )
            # a target outside the person's reach: the same status as a bad plan, and a refusal
            if key.startswith("request ") and response.status_code == 400:
                if "Unknown target." in response.content.decode():
                    self.put(key, [400, "out of reach"])
            transaction.set_rollback(True)
        if method != "get" and response.status_code < 300:
            contexts.clear()  # one built during the write saw what is now rolled back
        model, _, what = key.split(" | ")
        spent = self.spent.setdefault(f"{model} | {what}", [0, 0.0, 0])
        spent[0] += 1
        spent[1] += time.perf_counter() - start
        spent[2] += self.queries - queries
        return response

    def count(self, execute: Any, sql: Any, params: Any, many: bool, context: Any) -> Any:
        self.queries += 1
        return execute(sql, params, many, context)

    def begin(self, person: str) -> None:
        """What follows is asked of this person."""
        self.person = person
        cache.clear()
        contexts.clear()
        self.profile.disable()
        if person == "administrator":  # asks the most
            self.profile.enable()

    def copy(self, key: str, source: str) -> None:
        """The answer of `source` for this person, without asking."""
        self.put(key, self.answers[source][self.person])
        if self.person in self.texts.get(source, {}):
            self.texts.setdefault(key, {})[self.person] = self.texts[source][self.person]

    def times(self) -> str:
        out = io.StringIO()
        print(f"requests {self.sent}", file=out)
        for what, (count, seconds, queries) in sorted(self.spent.items(), key=lambda i: -i[1][1])[
            :40
        ]:
            print(
                f"{seconds:8.1f} s {count:6.0f} x {queries / count:6.0f} queries  {what}", file=out
            )
        print("the administrator's requests:", file=out)
        stats = pstats.Stats(self.profile, stream=out)
        stats.sort_stats("tottime").print_stats(30)
        stats.sort_stats("cumulative").print_stats(60)
        return out.getvalue()


# What a person reaches, built once per person: the same question of the same database.
# Every probe is
# rolled back, so it stays true; `Taken.call` forgets it after a write that went through.
contexts: dict[Any, Any] = {}


@contextmanager
def contexts_once() -> Iterator[None]:
    original = AuthorityContext.__dict__["for_user"]

    # `readings` only saves queries: no part of the question
    def once(cls: Any, /, user: Any, *args: Any, readings: Any = None, **kwargs: Any) -> Any:
        key = (getattr(user, "pk", None), args, tuple(sorted(kwargs.items())))
        if key not in contexts:
            contexts[key] = original.__func__(cls, user, *args, **kwargs)
        return contexts[key]

    contexts.clear()
    AuthorityContext.for_user = classmethod(once)  # type: ignore[method-assign, assignment]
    try:
        yield
    finally:
        AuthorityContext.for_user = original  # type: ignore[method-assign]
        contexts.clear()


def json_of(response: Any) -> Any:
    if not response.get("Content-Type", "").startswith("application/json"):
        return None
    return response.json()


def rows_seen(api: Any, url: str, names: dict[str, str]) -> Any:
    """The sample rows a list gives, by their names, following every page."""

    def seen(response: Any) -> list[str]:
        data = response.json()
        if isinstance(data, list):  # a list without pages
            data = {"results": data}
        results = list(data["results"])
        while data.get("next"):
            data = api.get(data["next"]).json()
            results += data["results"]
        return sorted({names[str(r["id"])] for r in results if str(r["id"]) in names})

    return api, url, seen


def shown(response: Any) -> list[str]:
    """The fields of a form's record, and every yes or no it says about this person."""
    data = response.json()
    return sorted(f"{k}={v}" if isinstance(v, bool) else k for k, v in data.items())


def api_of(user: Any) -> Any:
    api = api_as(user)
    api.raise_request_exception = False
    return api


def of(row: Any, user: Any) -> Any:
    return row(user) if isfunction(row) else row


def arguments(model: str, action: str, world: Any) -> dict[str, Any]:
    """A body that gets an action past its own field checks to the checks of who may."""
    env = world.envs["A1-stg"].pk
    bodies: dict[tuple[str, str], dict[str, Any]] = {
        ("accounts.User", "set_permission"): {"capability": "view_logs", "level": "all"},
        ("accounts.User", "clear_permission"): {"capability": "view_logs"},
        ("monitoring.Incident", "acknowledge"): {"note": "seen"},
        ("operations.Operation", "approve"): {"plan_revision": 1, "code": "000000"},
        ("operations.Operation", "reject"): {"reason": "no"},
        ("operations.Operation", "cancel"): {"reason": "no"},
        ("operations.Operation", "fail"): {"note": "no"},
        ("operations.Operation", "revise"): {"arguments": {}},
        ("discovery.Resource", "accept"): {"environment": env},
        ("discovery.Resource", "edit"): {"environment": env},
        ("discovery.Resource", "adopt-many"): {"environment": env, "resources": []},
        ("discovery.Resource", "adoption-preview"): {"environment": env, "resources": []},
    }
    return bodies.get((model, action), {})


def model_probes(take: Taken, group: str, world: Any, who: dict[str, Any], found: Any) -> None:
    for name, user in who.items():
        take.begin(name)
        api = api_of(user)
        for model in GROUPS[group]:
            declared = VIEWSETS[model].api
            base = f"/api/v1/models/{declared.slug}"
            samples = {label: of(row, user) for label, row in found[model].items()}
            names = {str(obj.pk): label for label, obj in samples.items()}
            _, url, seen = rows_seen(
                api, f"{base}/?page_size=100{LIST_ARGUMENTS.get(model, '')}", names
            )
            take.call(f"{model} | - | list", api, "get", url, value=seen)
            take.call(f"{model} | - | add", api, "post", f"{base}/")
            for action in declared.actions:
                if not action.detail:
                    url = f"{base}/actions/{action.key}"
                    body = arguments(model, action.key, world)
                    take.call(f"{model} | - | action:{action.key}", api, action.method, url, body)
            record_probes(take, api, declared, model, samples, world)


def record_probes(
    take: Taken, api: Any, declared: Any, model: str, samples: dict[str, Any], world: Any
) -> None:
    """Detail, edit, delete and each action on each record. Where the answer cannot depend on the
    record, it is asked once and copied:
    - a detail refused with 403 is the access rows' refusal of the model, the same for every record,
      and whoever may not read may not write (`test_access_rows_agree_with_the_api.py`);
    - a detail that answers 404 hides the record, and every edit, delete and action looks the record
      up the same way first;
    - 405 says the model does not offer the method.
    A model without a detail page (`list_only`) is asked for every record."""
    first: dict[tuple[Any, str], str] = {}  # (status of the detail, what) -> the key to copy from
    refused_detail = ""
    base = f"/api/v1/models/{declared.slug}"
    for label, obj in samples.items():
        one, key = f"{base}/{obj.pk}", f"{model} | {label}"
        if refused_detail and not declared.list_only:
            take.copy(f"{key} | detail", refused_detail)
            status_ = 403
        else:
            status_ = take.call(f"{key} | detail", api, "get", one, value=shown).status_code
            refused_detail = f"{key} | detail" if status_ == 403 else ""
        writes: list[tuple[str, str, str, dict[str, Any]]] = [
            ("edit", "patch", one, {}),
            ("delete", "delete", one, {}),
        ]
        writes += [
            (f"action:{a.key}", a.method, f"{one}/actions/{a.key}", arguments(model, a.key, world))
            for a in declared.actions
            if a.detail
        ]
        for what, method, url, body in writes:
            source = first.get((status_, what))
            if source:
                take.copy(f"{key} | {what}", source)
                continue
            answer = take.call(f"{key} | {what}", api, method, url, body).status_code
            hidden = status_ in (403, 404) and answer in (403, 404, 405)
            if not declared.list_only and (hidden or answer == 405):
                first[status_, what] = f"{key} | {what}"


def body_probes(take: Taken, group: str, world: Any, who: dict[str, Any], found: Any) -> None:
    """Writes whose right depends on what is sent: at the person's own place and at another."""
    a, b, stg_a, stg_b = world.a, world.b, world.envs["A1-stg"], world.envs["B1-stg"]
    target = found["accounts.User"]["plain"]
    developer = found["accounts.Role"]["developer"]
    url = "/api/v1/models/"
    places = {"client A": (a, world.a1, stg_a, "A1"), "client B": (b, world.b1, stg_b, "B1")}
    sent: list[tuple[str, str, str, str, dict[str, Any]]] = []  # group, key, method, url, body

    def send(in_group: str, model: str, what: str, body: dict[str, Any], on: Any = None) -> None:
        address = f"{url}{model.lower()}/" + (f"{on.pk}" if on else "")
        sent.append((in_group, f"{model} | {what}", "patch" if on else "post", address, body))

    for label, (client, project, env, repo) in places.items():
        send("inventory", "tenancy.Project", f"{label} | add", {"client": client.pk, "name": "new"})
        send("inventory", "tenancy.Environment", f"{label} | add",
             {"project": project.pk, "name": "new", "kind": "staging"})  # fmt: skip
        send("inventory", "tenancy.Client", f"{label} | rename", {"name": "Renamed"}, client)
        send("inventory", "tenancy.Project", f"{label} | rename", {"name": "Renamed"}, project)
        send("inventory", "tenancy.Environment", f"{label} | rename", {"name": "Renamed"}, env)
        new_repo = {"project": project.pk, "address": "https://example.com/more.git"}
        send("inventory", "source.Repository", f"{label} | add", new_repo)
        send("inventory", "source.Repository", f"{label} | add private",
             {**new_repo, "allow_internal": True})  # fmt: skip
        send("inventory", "source.EnvironmentBranch", f"{label} | add",
             {"environment": env.pk, "branch": found["source.Branch"][repo].pk})  # fmt: skip
        send("operations", "monitoring.AlertMute", f"{label} | add", {"environment": env.pk})
        send("operations", "monitoring.MaintenanceWindow", f"{label} | add",
             {"environment": env.pk, "reason": "r", "starts_at": "2030-01-01T00:00:00Z",
              "ends_at": "2030-01-02T00:00:00Z"})  # fmt: skip
        send("people", "accounts.Grant", f"{label} | add",
             {"user": target.pk, "role": developer.pk, "client": client.pk})  # fmt: skip
    send("inventory", "tenancy.Client", "- | add named", {"name": "New", "slug": "new"})
    send("inventory", "discovery.Resource", "db-a | correct version", {"version": "19.0"},
         found["discovery.Resource"]["db-a"])  # fmt: skip
    send("people", "accounts.SavedFilter", "- | add shared",
         {"name": "s", "model": "tenancy.client", "shared": True})  # fmt: skip
    send("people", "accounts.SavedFilter", "shared | rename", {"name": "other"},
         found["accounts.SavedFilter"]["shared"])  # fmt: skip
    send("people", "accounts.ServiceAccount", "- | add named", {"username": "new-svc"})
    send("people", "accounts.User", "- | add named",
         {"username": "new-person", "email": "n@example.com"})  # fmt: skip
    for name, user in who.items():
        take.begin(name)
        api = api_of(user)
        for in_group, key, method, address, body in sent:
            if in_group == group:
                take.call(key, api, method, address, body)


def request_probes(take: Taken, world: Any, who: dict[str, Any]) -> None:
    """Asking for each kind of operation, on staging, production and a server."""
    host = Host.objects.get(name="h1")
    envs = {n: ("environment", world.envs[n].pk) for n in ("A1-stg", "A1-prod", "B1-stg")}
    targets = {
        "environment": envs,
        "project": {"A1": ("project", world.a1.pk), "B1": ("project", world.b1.pk)},
        "host": {"server": ("host", host.pk)},
        "client": {"A": ("client", world.a.pk), "B": ("client", world.b.pk)},
    }
    valid: dict[str, dict[str, Any]] = {
        "noop.echo": {"message": "x"},
        "agent.noop_marker": {"name": "m"},
    }

    repositories = dict(apps.get_model("source.Repository").objects.values_list("project_id", "pk"))
    # by environment: its backup, and the destination that has its store
    backups = dict(apps.get_model("backup.Backup").objects.values_list("environment_id", "pk"))
    stores = apps.get_model("backup.Repository").objects
    destinations = dict(stores.values_list("environment_id", "destination_id"))

    def state(response: Any) -> Any:
        return response.json().get("state")

    for name, user in who.items():
        take.begin(name)
        api = api_of(user)
        for kind, action in sorted(ACTIONS.items()):
            for target_type in sorted(action.target_types):
                for label, (type_, pk) in targets[target_type].items():
                    if kind.startswith("source."):  # names the project's own repository
                        valid[kind] = {"repository": repositories[pk]}
                    if kind == "backup.destination.test":
                        valid[kind] = {"destination": destinations[pk]}
                    if kind == "backup.backup.send":
                        valid[kind] = {"backup": backups[pk], "destination": destinations[pk]}
                    body = {
                        "action_type": kind,
                        "action_version": action.version,
                        "targets": [{"type": type_, "id": pk}],
                        "arguments": {"unit": "odoo.service"}
                        if type_ == "host" and "service" in kind
                        else valid.get(kind, {}),
                    }
                    take.call(
                        f"request {kind} | {label} | add", api, "post",
                        "/api/v1/models/operations.operation/", body, value=state,
                    )  # fmt: skip


def view_parts(node: Any) -> list[str]:
    """The tabs, buttons, fields and filters of a screen, by their keys."""
    if isinstance(node, list):
        return [part for item in node for part in view_parts(item)]
    if not isinstance(node, dict):
        return []
    own = []
    if "type" in node:
        name = node.get("key") or node.get("field") or node.get("name") or node.get("label") or ""
        own = [f"{node['type']}:{name}"]
    return own + [part for value in node.values() for part in view_parts(value)]


def screen_probes(take: Taken, world: Any, who: dict[str, Any], found: Any) -> None:
    """Menu, screens with their tabs and buttons, the Attention page."""
    for name, user in who.items():
        take.begin(name)
        api = api_of(user)

        def entries(response: Any) -> list[str]:
            return sorted(
                f"{item['label']} {scrub(item['route'])}"
                for app in response.json()["apps"]
                for item in app["items"]
            )

        take.call("menu | - | list", api, "get", "/api/v1/navigation?version=2", value=entries)
        for model in sorted(declarations()):

            def screen(response: Any) -> dict[str, Any]:
                data = response.json()
                return {
                    "create": bool(data["create"]["allowed"]),
                    "parts": sorted(set(view_parts([data["list"], data["form"]]))),
                    "shared filters": (data["list"] or {}).get("shared_filters"),
                    "bulk": "bulk" in (data["list"] or {}),
                }

            take.call(f"screen {model} | - | detail", api, "get", f"/api/v1/views/{model}",
                      value=screen)  # fmt: skip

        def lines(response: Any) -> list[str]:
            return sorted(
                {
                    f"{r['kind']} {scrub(str(r.get('title', '')))}"
                    for r in response.json()["results"]
                }
            )

        take.call(
            "attention | - | list", api, "get", "/api/v1/attention?page_size=100", value=lines
        )


def address_probes(take: Taken, world: Any, who: dict[str, Any], found: Any) -> None:
    """Addresses that are no model, logs, and the pages the server renders."""
    operation = found["operations.Operation"]["targets client-a"]
    error = ServerError.objects.create(
        error_id="e" * 32, method="GET", path="/x", version="1", exception_type="E",
        message="m", traceback="t",
    )  # fmt: skip
    sections = sorted(set(Setting.objects.exclude(section="").values_list("section", flat=True)))
    host = found["agents.Host"]["h1"]
    subjects = {f"environment {n}": f"environment:{world.envs[n].pk}"
                for n in ("A1-stg", "A1-prod", "A2-stg", "B1-stg")}  # fmt: skip
    subjects["server"] = f"host:{host.pk}"
    subjects["resource"] = f"resource:{found['discovery.Resource']['odoo A1-prod'].pk}"
    calls: list[tuple[str, str, str, Any]] = [
        ("roles", "list", "get", "/api/v1/roles"),
        ("role levels developer", "detail", "get", "/api/v1/role-capability-levels?role=developer"),
        ("role levels developer", "edit", "patch", "/api/v1/role-capability-levels"),
        ("session limits", "detail", "get", "/api/v1/session-limits"),
        ("session limits", "edit", "patch", "/api/v1/session-limits"),
        ("server error", "detail", "get", f"/api/v1/errors/{error.pk}/"),
        ("operation history", "list", "get", f"/api/v1/operations/{operation.pk}/audit-events"),
        ("lease", "edit", "post", "/api/v1/leases/reconcile"),
        ("module description", "detail", "get", "/api/v1/modules/base/description/"),
        ("design page", "detail", "get", "/design/components"),
        ("settings page", "detail", "get", "/settings"),
        ("access page", "detail", "get", "/access"),
    ]
    for section in sections:
        url = f"/api/v1/settings/{section}"
        calls += [(f"settings {section}", "detail", "get", url),
                  (f"settings {section}", "edit", "patch", url)]  # fmt: skip
    for name, user in who.items():
        take.begin(name)
        api = api_of(user)
        api.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        for place, what, method, url in calls:
            body = {"role": "developer", "levels": {}} if "levels" in place else None
            take.call(f"address {place} | - | {what}", api, method, url, body)
        for label, subject in subjects.items():
            take.call(
                f"logs | {label} | detail", api, "get",
                f"/api/v1/monitoring/logs/sources/?subject={subject}",
                value=lambda r: sorted(scrub(s["key"]) for s in r.json()["sources"]),
            )  # fmt: skip
    for label, incident in found["monitoring.Incident"].items():
        told = {user.pk for user in recipients_for(incident)}
        for name, user in who.items():
            take.person = name
            take.put(f"alerts | {label} | told", user.pk in told)


def take_group(group: str, world: Any) -> Taken:
    who = rules_world.everyone(world)
    found = rules_world.records(world, who)
    list(get_resolver().url_patterns)  # the routes fill VIEWSETS
    served = {m for m in VIEWSETS if m.split(".")[0] in apps.app_configs}
    listed = {m for models in GROUPS.values() for m in models}
    # a test add-on's model is not part of the product
    assert served - {"sample_extension.Notebook"} == listed, served ^ listed
    empty = [m for m in listed if not found.get(m)]
    assert not empty, f"models without a sample row: {empty}"
    take = Taken()
    with contexts_once(), connection.execute_wrapper(take.count):
        probe_group(take, group, world, who, found)
    take.profile.disable()
    assert not take.errors, "\n".join(take.errors[:60])
    return take


def probe_group(take: Taken, group: str, world: Any, who: dict[str, Any], found: Any) -> None:
    if group == "places":
        screen_probes(take, world, who, found)
        address_probes(take, world, who, found)
    else:
        model_probes(take, group, world, who, found)
        body_probes(take, group, world, who, found)
        if group == "operations":
            request_probes(take, world, who)


# The only differences later packets may make, by name. Everything else must stay as stored.

REFUSED = (403, 404)
# A status that is not a refusal of the person: done, or refused for what was sent or its state.
LET_IN = (200, 201, 202, 204, 400, 409)


def status(value: Any) -> Any:
    return value[0] if isinstance(value, list) else value


def role_of(person: str) -> str:
    """The roles of a person of `rules_world.everyone` who has a live line as a person."""
    if person.startswith("service-of") or person in ("ended", "deactivated", "nobody"):
        return ""
    if person.startswith("administrator"):
        return "administrator"
    named = {"two-lines": "developer operations", "raised": "developer", "no-view": "developer",
             "lowered": "operations"}  # fmt: skip
    return named.get(person, person.split("@")[0])


def opened(old: Any, new: Any) -> bool:
    return status(old) in REFUSED and status(new) in LET_IN


def decision_119(person: str, key: str, old: Any, new: Any) -> bool:
    """Operations and developers take over the incidents assigned to them."""
    model, _, what = key.split(" | ")
    return (
        model == "monitoring.Incident"
        and what in ("list", "detail", "action:acknowledge")
        and bool({"operations", "developer"} & set(role_of(person).split()))
        and opened(old, new)
    )


def decision_120(person: str, key: str, old: Any, new: Any) -> bool:
    """Consultants and developers add clients and projects."""
    model, _, what = key.split(" | ")
    if not {"developer", "functional_consultant"} & set(role_of(person).split()):
        return False
    if model in ("tenancy.Client", "tenancy.Project"):
        return what in ("add", "add named", "list") and opened(old, new)
    return model in ("screen tenancy.Client", "screen tenancy.Project") and screen_grew(old, new)


def consultants_and_developers_change(person: str, key: str, old: Any, new: Any) -> bool:
    """Owner question 1, answered B: they change what they are assigned to."""
    model, _, what = key.split(" | ")
    if not {"developer", "functional_consultant"} & set(role_of(person).split()):
        return False
    if model.removeprefix("screen ") not in (
        "tenancy.Client", "tenancy.Project", "tenancy.Environment",
    ):  # fmt: skip
        return False
    if model.startswith("screen "):
        return screen_grew(old, new)
    changes = ("add", "edit", "rename", "delete", "action:deactivate", "action:reactivate")
    return what in changes and opened(old, new)


def screen_grew(old: Any, new: Any) -> bool:
    """A screen that offers more: nothing that was there is gone."""
    if status(old) != 200 or status(new) != 200:
        return False
    before, after = old[1], new[1]
    return set(before["parts"]) <= set(after["parts"]) and after["create"] >= before["create"]


def last_administrator_never_ends(person: str, key: str, old: Any, new: Any) -> bool:
    """Protection 1: the last administrator line without an end date stays."""
    model, _, what = key.split(" | ")
    return (
        (model, what) in (("accounts.Grant", "delete"), ("accounts.User", "action:deactivate"))
        and status(old) in (200, 204)
        and new == 409
    )


def roles_for_who_manages_access(person: str, key: str, old: Any, new: Any) -> bool:
    """Inventory O7: the list of roles is read only by who manages access."""
    return (
        key == "address roles | - | list"
        and role_of(person) != "administrator"
        and status(old) == 200
        and new in REFUSED
    )


# Written out, not asked of the product: a model that wrongly stops taking a new record still fails.
NOBODY_CREATES = (
    "audit.AuditEvent", "discovery.Candidate", "discovery.Resource", "modules.Module",
    "monitoring.Delivery", "monitoring.Incident", "source.Branch", "source.Commit",
)  # fmt: skip


def no_new_where_the_api_takes_none(person: str, key: str, old: Any, new: Any) -> bool:
    """Packet `oneform` (decision 115): these models' list routes take no POST, so their views
    no longer say New is allowed. Nothing else about the screen may change."""
    model, record, what = key.split(" | ")
    return (
        model.startswith("screen ")
        and model.removeprefix("screen ") in NOBODY_CREATES
        and (record, what) == ("-", "detail")
        and status(old) == 200
        and old[1]["create"] is True
        and new == [200, {**old[1], "create": False}]
    )


ALLOWED = (
    decision_119, decision_120, consultants_and_developers_change,
    last_administrator_never_ends, roles_for_who_manages_access, no_new_where_the_api_takes_none,
)  # fmt: skip


def folded(cells: dict[str, dict[str, Any]]) -> str:
    """Each key with its answers, and for each answer who gets it."""
    out = {}
    for key, by_person in cells.items():
        same: dict[str, list[str]] = {}
        for person, value in by_person.items():
            same.setdefault(json.dumps(value, sort_keys=True), []).append(person)
        out[key] = {answer: " ".join(sorted(people)) for answer, people in same.items()}
    lines = [f"{json.dumps(k)}: {json.dumps(v, sort_keys=True)}" for k, v in sorted(out.items())]
    return "{\n" + ",\n".join(lines) + "\n}\n"


def unfolded(text: str) -> dict[str, dict[str, Any]]:
    return {
        key: {p: json.loads(answer) for answer, people in by.items() for p in people.split()}
        for key, by in json.loads(text).items()
    }


def differences(stored: dict[str, Any], taken: dict[str, Any]) -> list[str]:
    """One line for each person and key whose answer is not the stored one."""
    found = []
    for key in sorted(stored.keys() | taken.keys()):
        old_by, new_by = stored.get(key, {}), taken.get(key, {})
        for person in sorted(old_by.keys() | new_by.keys()):
            old, new = old_by.get(person), new_by.get(person)
            if old == new:
                continue
            if old is not None and new is not None:
                if any(allows(person, key, old, new) for allows in ALLOWED):
                    continue
            model, record, what = key.split(" | ")
            found.append(
                f"person {person} | model {model} | record {record} | action {what}: "
                f"was {json.dumps(old)}, is {json.dumps(new)}"
            )
    return found


def compare(group: str, world: Any, tmp_path: Path) -> None:
    replace_key()  # as in `access_snapshot`: an earlier test's flush takes the key
    taken = take_group(group, world)
    report = taken.times()
    (tmp_path / f"time_{group}.txt").write_text(report, encoding="utf-8")
    print(report)
    answers, texts = DATA / f"rights_{group}.json", DATA / f"rights_{group}_texts.json"
    new_answers, new_texts = folded(taken.answers), folded(taken.texts)
    if WRITE_ANSWERS:
        answers.write_text(new_answers, encoding="utf-8", newline="\n")
        texts.write_text(new_texts, encoding="utf-8", newline="\n")
    # also where a failed run leaves them, to be looked at or copied
    (tmp_path / answers.name).write_text(new_answers, encoding="utf-8", newline="\n")
    (tmp_path / texts.name).write_text(new_texts, encoding="utf-8", newline="\n")
    assert answers.exists(), f"no stored answers; this run's are in {tmp_path}"
    found = differences(unfolded(answers.read_text(encoding="utf-8")), unfolded(new_answers))
    if found:
        more = f"\n... and {len(found) - 80} more" if len(found) > 80 else ""
        pytest.fail(
            f"{len(found)} answers about rights changed:\n" + "\n".join(found[:80]) + more,
            pytrace=False,
        )
    if not texts.exists() or texts.read_text(encoding="utf-8") != new_texts:
        warnings.warn(f"the words of a refusal changed: {texts.name}", stacklevel=2)
