"""A small world for the record-rule tests: every model that has a scope, with rows only some
people may see, and the rows each person sees (`visible`). The snapshot in
`tests/data/rule_rows.json` was taken from the Python scope functions, before record rules."""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from allauth.mfa.models import Authenticator
from django.urls import get_resolver
from django.utils import timezone

from base.accounts.authority import AuthorityContext
from base.accounts.models import (
    AccountToken,
    ApiToken,
    Grant,
    PersonCapability,
    Role,
    SavedFilter,
    User,
)
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tracking import track
from base.view_engine.registry import VIEWSETS
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.agents.models import Host
from fleet.operations import outbox
from fleet.operations.models import Operation, OperationTarget

MODELS = (
    "tenancy.Client", "tenancy.Project", "tenancy.Environment",
    "accounts.User", "accounts.Grant", "accounts.Invitation", "accounts.ServiceAccount",
    "accounts.Role", "accounts.ApiToken", "accounts.SavedFilter",
    "agents.Host", "operations.Operation",
    "discovery.Scan", "discovery.Resource", "discovery.Relation", "discovery.DriftProposal",
    "discovery.Candidate",
)  # fmt: skip


def people(world: Any) -> dict[str, User]:
    """The five people of part 1b, plus one who may discover servers."""

    def staff(name: str, role: str) -> User:
        user = make_user(name)
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client=world.a)
        return user

    admin = make_admin("rule-admin")
    service = User.objects.create(
        username="rule-svc", is_service_account=True, service_account_owner=admin, is_active=True
    )
    Grant.objects.create(user=service, role=Role.objects.get(key="developer"), client=world.a)
    finder = staff("rule-finder", "developer")
    PersonCapability.objects.create(user=finder, capability="discover_hosts", level="all")
    return {
        "administrator": admin,
        "developer": staff("rule-dev", "developer"),
        "functional_consultant": staff("rule-fc", "functional_consultant"),
        "nobody": make_user("rule-nobody"),
        "service_account": service,
        "discoverer": finder,
    }


def operation(key: str, admin: User, *targets: dict[str, Any]) -> Operation:
    op = Operation.objects.create(
        principal=admin, action_type="x", action_version=1, idempotency_key=key,
        request_hash="0" * 64, targets=[],
    )  # fmt: skip
    for target in targets:
        OperationTarget.objects.create(operation=op, **target)
    return op


def build(world: Any, who: dict[str, User]) -> SimpleNamespace:
    admin, dev = who["administrator"], who["developer"]
    a, b, a1 = world.a, world.b, world.a1
    stg_a, stg_b = world.envs["A1-stg"], world.envs["B1-stg"]
    host = Host.objects.create(name="h1", created_by=admin)
    Host.objects.create(name="h2", created_by=admin)
    ops = {
        "client-a": operation("client-a", admin, {"target_client": a, "client": a}),
        "env-b": operation("env-b", admin, {"target_environment": stg_b, "client": b}),
        "project-a-client-b": operation(
            "project-a-client-b",
            admin,
            {"target_project": a1, "client": a},
            {"target_client": b, "client": b},
        ),  # fmt: skip
        "host": operation("host", admin, {"target_host": host}),
        "none": operation("none", admin),
        "client-a-host": operation(
            "client-a-host", admin, {"target_client": a, "client": a}, {"target_host": host}
        ),
    }
    scan = Scan.objects.create(operation=ops["host"], host=host, state=Scan.State.SUCCEEDED)
    now = timezone.now()

    def resource(name: str, kind: str, env: Any = None, state: str = "adopted") -> Resource:
        return Resource.objects.create(
            kind=kind, identity=name, name=name, host=host, environment=env, state=state,
            first_seen=now, last_seen=now, first_scan=scan, last_scan=scan,
        )  # fmt: skip

    db_a, db_b = resource("db-a", "database", stg_a), resource("db-b", "database", stg_b)
    serving = resource("runtime-serves-a", "runtime", None)
    files = resource("filestore-of-a", "filestore", None)
    free = resource("candidate-free", "runtime", None, "candidate")
    toward_b = resource("candidate-toward-b", "runtime", None, "candidate")
    away_b = resource("candidate-away-b", "filestore", None, "candidate")
    rows = [
        ("serves", serving, db_a), ("stored_in", db_a, files),
        ("serves", toward_b, db_b), ("stored_in", db_b, away_b),
    ]  # fmt: skip
    for kind, source, target in rows:
        Relation.objects.create(kind=kind, source=source, target=target, basis="x", last_scan=scan)
    for res in (db_a, db_b):
        DriftProposal.objects.create(resource=res, scan=scan, changes={})
    svc = who["service_account"]
    ApiToken.objects.create(
        service_account=svc, prefix="tok-aaaa", token_hash="a" * 64, created_by=admin
    )
    invited = make_user("rule-invited")
    invited.is_active = False
    invited.save()
    track(invited, None)
    AccountToken.objects.create(
        user=invited, token_hash="b" * 64, purpose="invite",
        expires_at=now + timedelta(days=1),
    )  # fmt: skip
    for owner, name, shared in ((admin, "mine-admin", False), (dev, "mine-dev", False),
                                (admin, "shared", True)):  # fmt: skip
        SavedFilter.objects.create(owner=owner, name=name, model="tenancy.client", shared=shared)
    return SimpleNamespace(free=free, ops=ops)


def label(obj: Any) -> str:
    kind = type(obj).__name__
    if kind == "Grant":
        return f"{obj.user.username}:{obj.role.key}"
    if kind == "Relation":
        return f"{obj.source.name}>{obj.kind}>{obj.target.name}"
    if kind == "DriftProposal":
        return str(obj.resource.name)
    if kind == "Scan":
        return str(obj.operation.idempotency_key)
    if kind == "Operation":
        return str(obj.idempotency_key)
    if kind == "Role":
        return str(obj.key)
    if kind == "ApiToken":
        return str(obj.prefix)
    if kind in ("AccountToken", "Invitation"):
        return str(obj.user.username)
    return str(getattr(obj, "username", None) or obj.name)


def visible(who: dict[str, User]) -> dict[str, dict[str, list[str]]]:
    """For each person and model, the sorted labels of the rows the model API's scope returns."""
    list(get_resolver().url_patterns)  # the routes fill VIEWSETS
    result: dict[str, dict[str, list[str]]] = {}
    for name, user in who.items():
        result[name] = {}
        for model in MODELS:
            api = VIEWSETS[model].api
            ctx = AuthorityContext.for_user(user, api.capability)
            result[name][model] = sorted(label(row) for row in api.rows(ctx, "list"))
    return result


# Who may do what today (decision 121): every kind of person, and rows of every model at every
# place. `people` and `build` above stay as they are: a stored snapshot depends on them.
ROLES = ("administrator", "operations", "developer", "functional_consultant")
PLACES = ("client", "project", "environment")
RAISED = ("add_servers", "adopt_inventory", "approve_prod_change", "discover_hosts",
          "mail_clear_history", "receive_alerts", "view_logs")  # fmt: skip
LOWERED = ("manage_source", "receive_alerts", "restart_service", "trigger_backup", "view_logs")


def everyone(world: Any) -> dict[str, User]:
    """Each person of the access snapshot, by the name the stored file calls them."""
    past = timezone.now() - timedelta(days=1)
    at = {"client": world.a, "project": world.a1, "environment": world.envs["A1-stg"]}

    def line(user: User, role: str, place: str = "client", **more: Any) -> None:
        scope = {place: at[place]} if place else {}
        Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope, **more)

    def person(name: str, *lines: tuple[str, str], **levels: str) -> User:
        user = make_user(f"all-{name}")
        for role, place in lines:
            line(user, role, place)
        for capability, level in levels.items():
            PersonCapability.objects.create(user=user, capability=capability, level=level)
        return user

    def service(name: str, owner: User) -> User:
        user = User.objects.create(
            username=f"all-{name}", is_service_account=True, service_account_owner=owner
        )
        line(user, "developer")
        return user

    who = {f"{role}@{place}": person(f"{role}-{place}", (role, place))
           for role in ROLES for place in PLACES}  # fmt: skip
    admin = who["administrator"] = make_admin("all-admin")
    who["two-lines"] = person("two", ("developer", "client"))
    Grant.objects.create(
        user=who["two-lines"], role=Role.objects.get(key="operations"), client=world.b
    )
    who["raised"] = person(
        "raised", ("developer", "client"), **dict.fromkeys(RAISED, "all"), manage_source="all"
    )
    who["lowered"] = person("lowered", ("operations", "client"), **dict.fromkeys(LOWERED, "none"))
    who["no-view"] = person("no-view", ("developer", "client"), view_inventory="none")
    who["administrator-lowered"] = make_admin("all-admin-lowered")
    for capability in ("view_inventory", "discover_hosts"):
        PersonCapability.objects.create(
            user=who["administrator-lowered"], capability=capability, level="none"
        )
    who["ended"] = person("ended")
    line(who["ended"], "developer", expires_at=past)
    who["administrator-no-2fa"] = person("no2fa", ("administrator", ""))
    Authenticator.objects.filter(user=who["administrator-no-2fa"]).delete()
    who["deactivated"] = person("gone", ("developer", "client"))
    who["deactivated"].is_active = False
    who["deactivated"].save()
    track(who["deactivated"], None)
    who["nobody"] = person("nobody")
    who["service-of-administrator"] = service("svc-admin", admin)
    who["service-of-developer"] = service("svc-dev", who["developer@client"])
    return who


def records(world: Any, who: dict[str, User]) -> dict[str, dict[str, Any]]:
    """Model -> label -> row. A row that is a function of the person is that person's own."""
    from django.apps import apps

    from backup import stores
    from mail.models import Message, Notification

    admin, a, b, a1, b1 = who["administrator"], world.a, world.b, world.a1, world.b1
    built = build(
        world,
        {"administrator": admin, "developer": who["developer@client"],
         "service_account": who["service-of-administrator"]},
    )  # fmt: skip
    now = timezone.now()
    envs = world.envs
    spots = {name: envs[name] for name in ("A1-stg", "A1-prod", "A2-stg", "B1-stg")}
    found: dict[str, dict[str, Any]] = {}

    def model(name: str) -> Any:
        return apps.get_model(name)

    def make(of_model: str, /, **fields: Any) -> Any:
        return model(of_model)._default_manager.create(**fields)

    def rows(name: str, **labelled: Any) -> None:
        found.setdefault(name, {}).update(labelled)

    def put(name: str, label_: str, obj: Any) -> None:
        found.setdefault(name, {})[label_] = obj

    # tenancy: beside the world, a client and a project nothing hangs on, and an inactive client
    empty = make("tenancy.Client", name="Empty", slug="empty")
    inactive = make("tenancy.Client", name="Off", slug="off", is_active=False)
    bare = make("tenancy.Project", client=a, name="A-bare")
    rows("tenancy.Client", A=a, B=b, empty=empty, inactive=inactive)
    rows("tenancy.Project", A1=a1, A2=world.a2, B1=b1, **{"A-bare": bare})
    for name, env in spots.items():
        put("tenancy.Environment", name, env)

    # people and their access
    plain = make_user("all-target")
    on_a = Grant.objects.create(user=plain, role=Role.objects.get(key="developer"), client=a)
    on_b = Grant.objects.create(user=plain, role=Role.objects.get(key="operations"), client=b)
    off = make_user("all-target-off")
    off.is_active = False
    off.save()
    track(off, None)
    rows("accounts.User", plain=plain, inactive=off, admin=make_admin("all-target-admin"),
         invited=User.objects.get(username="rule-invited"), self=lambda p: p)  # fmt: skip
    rows("accounts.Grant", **{
        "client A": on_a, "client B": on_b,
        "administrator": Grant.objects.get(user__username="all-target-admin"),
        "ended": Grant.objects.get(user=who["ended"]),
    })  # fmt: skip
    rows("accounts.Invitation", invited=model("accounts.Invitation").objects.first())
    svc = who["service-of-administrator"]
    rows("accounts.ServiceAccount", **{
        "of admin": model("accounts.ServiceAccount").objects.get(pk=svc.pk),
        "of developer": model("accounts.ServiceAccount").objects.get(
            pk=who["service-of-developer"].pk),
    })  # fmt: skip
    revoked = ApiToken.objects.create(
        service_account=svc, prefix="tok-bbbb", token_hash="c" * 64, created_by=admin,
        revoked_at=now,
    )  # fmt: skip
    rows("accounts.ApiToken", live=ApiToken.objects.get(prefix="tok-aaaa"), revoked=revoked)
    for role in ROLES:
        put("accounts.Role", role, Role.objects.get(key=role))
    own_filters = {
        name: SavedFilter.objects.create(owner=user, name="own", model="tenancy.client")
        for name, user in who.items()
    }
    by_pk = {user.pk: name for name, user in who.items()}
    rows("accounts.SavedFilter", own=lambda p: own_filters[by_pk[p.pk]],
         others=SavedFilter.objects.get(name="mine-admin"),
         shared=SavedFilter.objects.get(name="shared"))  # fmt: skip

    # settings and what belongs to nobody
    from base.audit import services as audit

    audit.record(admin, "operation.created", a, client=a)
    rows("audit.AuditEvent", any=model("audit.AuditEvent").objects.order_by("id").first())
    for key in ("base.mfa_required_roles", "base.scheduled_work"):
        row = model("configuration.Setting").objects.filter(key=key).first()
        if row:
            put("configuration.Setting", key, row)
    server = {"host": "127.0.0.1", "port": 1, "from_address": "s@example.com"}
    rows("mail_server.MailServer",
         active=make("mail_server.MailServer", name="one", **server),
         archived=make(
             "mail_server.MailServer", name="two", active=False, **server))  # fmt: skip
    for module in model("modules.Module").objects.order_by("name")[:2]:
        put("modules.Module", module.name, module)
    rows("vault.Secret", one=make("vault.Secret", name="one", ciphertext="x"))
    remote = {"kind": "s3", "endpoint": "https://127.0.0.1:1", "bucket": "bucket",
              "access_key_id": "key"}  # fmt: skip
    rows("backup_storage.Destination", **{
        "nobody's": make("backup_storage.Destination", name="d0", **remote),
        "client A": make("backup_storage.Destination", name="dA", client=a, **remote),
        "client B": make("backup_storage.Destination", name="dB", client=b, **remote),
    })  # fmt: skip

    # what the scan found
    host = Host.objects.get(name="h1")
    scan = Scan.objects.get()
    resources = {r.name: r for r in Resource.objects.all()}
    for name, env in spots.items():
        resources[f"odoo {name}"] = Resource.objects.create(
            kind="runtime", identity=f"odoo-{name}", name=f"odoo {name}", host=host,
            environment=env, state="adopted", flavor="compose",
            attributes={"project": "p", "service": f"s-{name}"},
            first_seen=now, last_seen=now, first_scan=scan, last_scan=scan,
        )  # fmt: skip
        put("discovery.Resource", f"odoo {name}", resources[f"odoo {name}"])
        database = resources[f"db {name}"] = Resource.objects.create(  # so there is a server
            kind="database", identity=f"db-{name}", name=f"db {name}", host=host,
            environment=env, state="adopted", first_seen=now, last_seen=now, first_scan=scan,
            last_scan=scan,
        )  # fmt: skip
        Relation.objects.create(
            kind="serves", source=resources[f"odoo {name}"], target=database, basis="x",
            last_scan=scan,
        )  # fmt: skip
    rows("discovery.Scan", h1=scan)
    rows("discovery.Resource", **{n: resources[n] for n in ("db-a", "db-b", "candidate-free")})
    rows("discovery.Candidate", free=built.free, **{"toward B": resources["candidate-toward-b"]})
    for relation in Relation.objects.select_related("source", "target"):
        if relation.source.name in ("runtime-serves-a", "db-b"):
            put("discovery.Relation", label(relation), relation)
    proposals = {p.resource.name: p for p in DriftProposal.objects.all()}
    rows("discovery.DriftProposal", A=proposals["db-a"], B=proposals["db-b"],
         accepted=make("discovery.DriftProposal", resource=resources["odoo A1-stg"], scan=scan,
                       changes={}, state="accepted"))  # fmt: skip
    for state in Host.State.values if hasattr(Host, "State") else ():
        when = {"revoked_at": now} if state == "revoked" else {}
        made = Host.objects.create(name=f"h-{state}", created_by=admin, state=state, **when)
        put("agents.Host", state, made)
    rows("agents.Host", h1=host)

    # operations in every state an action looks at
    def op(key: str, state: str, principal: User, env: Any, kind: str) -> Any:
        made = operation(f"{kind}-{key}-{env.pk}-{principal.pk}", principal,
                         {"target_environment": env, "client": env.client})  # fmt: skip
        Operation.objects.filter(pk=made.pk).update(
            state=state, action_type=kind, targets=[{"type": "environment", "id": env.pk}]
        )
        return started(made)

    def started(made: Any) -> Any:
        """With the plan and the start every real operation has, so that no action crashes."""
        made = Operation.objects.get(pk=made.pk)
        make("operations.PlanRevision", operation=made, number=1,
             content={"arguments": {}, "effects": []}, digest="0" * 64)  # fmt: skip
        outbox.enqueue_start(made)
        return made

    service = "core.service.restart"
    for env_name in ("A1-stg", "A1-prod", "B1-stg"):
        put("operations.Operation", f"waiting {env_name}",
            op("w", "waiting_for_approval", admin, envs[env_name], service))  # fmt: skip
    for state in Operation.State.values:
        put("operations.Operation", state, op(state, state, admin, envs["A1-stg"], service))
    mine = {
        state: {
            name: op(f"own-{state}", state, user, envs["A1-stg"], service)
            for name, user in who.items()
        }
        for state in ("waiting_for_approval", "queued", "failed", "rejected", "needs_attention")
    }
    for state, by_name in mine.items():
        put("operations.Operation", f"own {state}", lambda p, m=by_name: m[by_pk[p.pk]])
    for key in ("client-a", "env-b", "project-a-client-b", "host", "none"):
        # `build` gives them a made-up kind, which no real operation has
        Operation.objects.filter(pk=built.ops[key].pk).update(action_type=service)
        put("operations.Operation", f"targets {key}", started(built.ops[key]))

    # backups, source
    # What a transfer needs, in no list of samples: a folder of each client and a ready store in it.
    key = make("backup_storage.RecoveryKey", fingerprint="0" * 16, position=0)
    folders = {
        client.pk: make("backup_storage.Destination", name=f"folder {client.slug}", client=client,
                        kind="local", folder="/srv/backups")
        for client in (a, b)
    }  # fmt: skip
    for name in ("A1-stg", "A1-prod", "B1-stg"):
        env = spots[name]
        folder = folders[env.client.pk]
        make("backup.Repository", environment=env, destination=folder, key=key.fingerprint,
             period=stores.period(folder, now), path=f"store/{name}", ready_at=now)  # fmt: skip
        put("backup.Backup", name, make(
            "backup.Backup", environment=env, environment_name=env.name,
            project_name=env.project.name, client_name=env.client.name, database_name="db",
            database=resources[f"db {name}"],
            step_id=f"step-{name}", type="manual", state="usable", complete=True, name=f"b-{name}",
            manifest_sha256="0" * 64, started_at=now, data_as_of=now, received_at=now,
        ))  # fmt: skip
    for name, project in (("A1", a1), ("B1", b1)):
        repo = make("source.Repository", project=project, address=f"https://x.test/{name}.git",
                    host="x.test", path=f"/{name}.git", state="works")  # fmt: skip
        commit = make("source.Commit", repository=repo, number="1" * 40, committed_at=now)
        branch = make("source.Branch", repository=repo, name="main", commit=commit)
        put("source.Repository", name, repo)
        put("source.Commit", name, commit)
        put("source.Branch", name, branch)
        env = envs["A1-stg" if name == "A1" else "B1-stg"]
        put("source.EnvironmentBranch", name, make(
            "source.EnvironmentBranch", environment=env, branch=branch, project=project,
            repository=repo,
        ))  # fmt: skip
        put("deploy.Deployment", name, make(
            "deploy.Deployment", environment=env, commit=commit, commit_number=commit.number,
        ))  # fmt: skip

    # alerts
    rule = model("monitoring.AlertRule").objects.order_by("id").first()
    rows("monitoring.AlertRule", one=rule)
    incidents: dict[str, Any] = {}
    seen = {"rule": rule, "severity": "warning", "opened_at": now, "last_seen_at": now}
    for name in ("A1-stg", "A1-prod", "B1-stg"):
        incidents[name] = make("monitoring.Incident", environment=spots[name], subject=name, **seen)
    incidents["server"] = make("monitoring.Incident", host=host, subject="server", **seen)
    for state in ("acknowledged", "recovered"):
        other = Host.objects.create(name=f"h-inc-{state}", created_by=admin)
        incidents[state] = make(
            "monitoring.Incident", environment=spots["A2-stg"] if state == "acknowledged" else None,
            host=other if state == "recovered" else None, state=state, subject=state, **seen
        )  # fmt: skip
    for name, incident in incidents.items():
        put("monitoring.Incident", name, incident)
    later = now + timedelta(days=1)
    for name, scope in (("A1-stg", {"environment": spots["A1-stg"]}), ("B1", {"project": b1})):
        put("monitoring.MaintenanceWindow", name, make(
            "monitoring.MaintenanceWindow", starts_at=now, ends_at=later, reason="r", **scope
        ))  # fmt: skip
    own_mutes = {
        name: make("monitoring.AlertMute", user=user, environment=envs["B1-prod"])  # no incident
        for name, user in who.items()
    }
    rows("monitoring.AlertMute", own=lambda p: own_mutes[by_pk[p.pk]],
         others=make("monitoring.AlertMute", user=plain, project=a1))  # fmt: skip
    hook = {"kind": "webhook", "url": "https://127.0.0.1:1/x"}
    channel = make("monitoring.Channel", name="c1", **hook)
    rows("monitoring.Channel", active=channel,
         archived=make("monitoring.Channel", name="c2", active=False, **hook))  # fmt: skip
    extra = make("monitoring.AlertRecipient", address="x@example.com")
    rows("monitoring.AlertRecipient", everything=extra)
    rows("monitoring.Delivery", **{"A1-stg": make(
        "monitoring.Delivery", channel=channel, incident=incidents["A1-stg"],
        message_kind="opened",
    )})  # fmt: skip
    message = Message.objects.create(
        model="tenancy.client", record_id=str(a.pk), author=admin, kind="message", body="note"
    )
    notes = {
        name: Notification.objects.create(message=message, person=user, channel="bell")
        for name, user in who.items()
    }
    rows("mail.Notification", own=lambda p: notes[by_pk[p.pk]],
         others=Notification.objects.create(
             message=message, person=plain, channel="bell"))  # fmt: skip
    return found
