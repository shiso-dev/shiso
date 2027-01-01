"""Who may see and change a repository, and where its key may show."""

import json
from typing import Any

import pytest
from django.db import connection

from base.audit.models import AuditEvent, ServerError
from base.modules.apply import migrate_to_zero
from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import api_as, grant, make_user, world  # noqa: F401
from base.tests.m02_world import ensure_roles
from base.vault import services as vault
from base.vault.models import Secret
from source import services
from source.models import Repository
from source.tests.repository_helpers import (  # noqa: F401
    LIST,
    OTHER_HOST_KEY,
    PRIVATE_IP,
    add,
    api_of,
    confirmed,
    host,
    names,
    of,
)

pytestmark = pytest.mark.django_db
BEGIN = "PRIVATE KEY"
EXPORT = "/api/v1/exports/source.Repository"


@pytest.fixture(autouse=True)
def _roles(names: Any) -> None:  # noqa: F811
    ensure_roles()


def private_lines(repository: Repository) -> list[str]:
    text = vault.get(services.key_name(repository.pk))
    assert BEGIN in text
    return [line for line in text.splitlines() if len(line) > 20 and BEGIN not in line]


def everything_stored() -> str:
    """The text of every table but the vault's own."""
    found = []
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            if table != Secret._meta.db_table:
                cursor.execute(f'SELECT t::text FROM "{table}" t')  # noqa: S608
                found += [row[0] for row in cursor.fetchall()]
    return "\n".join(found)


def test_the_private_key_shows_nowhere(world: Any, caplog: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    made = add(boss, world.a1)
    assert made.status_code == 201, made.content
    repository = Repository.objects.get(pk=made.json()["id"])
    assert repository.public_key.startswith("ssh-ed25519 ")
    answers = [
        made,
        boss.get(of(repository.pk)),
        boss.get(LIST),
        boss.get(f"/api/v1/models/tenancy.project/{world.a1.pk}"),
        boss.get(EXPORT),
        boss.get("/api/v1/models/vault.secret/"),
        boss.get("/api/v1/models/audit.auditevent/"),
        boss.post(of(repository.pk, "new_key"), {}, format="json"),
    ]
    assert all(answer.status_code in (200, 201) for answer in answers)
    text = "\n".join(b"".join(answer).decode(errors="replace") for answer in answers)
    text += everything_stored() + caplog.text + repr(repository.__dict__)
    assert AuditEvent.objects.filter(action="repository.created").exists()
    for line in private_lines(repository):
        assert line not in text
    assert BEGIN not in text
    assert services.key_name(repository.pk) not in b"".join(answers[5]).decode()


def test_an_error_names_no_key(world: Any, monkeypatch: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    boss.raise_request_exception = False
    repository = confirmed(world.a1)
    lines = private_lines(repository)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the vault does not answer")

    monkeypatch.setattr(vault, "store", broken)
    answer = boss.post(of(repository.pk, "new_key"), {}, format="json")
    assert answer.status_code == 500
    stored = json.dumps([str(row.__dict__) for row in ServerError.objects.all()])
    assert not [line for line in lines if line in stored + answer.content.decode()]
    assert BEGIN not in stored


def test_another_clients_repository_does_not_exist(world: Any) -> None:  # noqa: F811
    theirs, ours = confirmed(world.b1), confirmed(world.a1)
    ann = api_of("ann", "developer", client=world.a)
    assert ann.get(of(ours.pk)).status_code == 200  # the route is there
    # A name that no random key can contain: base64 has no dash.
    type(world.b1).objects.filter(pk=world.b1.pk).update(name="client-b")
    assert [row["id"] for row in ann.get(LIST).json()["results"]] == [ours.pk]
    calls = [
        ann.get(of(theirs.pk)),
        ann.patch(of(theirs.pk), {"use": "submodule"}, format="json"),
        ann.delete(of(theirs.pk)),
        ann.post(of(theirs.pk, "new_key"), {}, format="json"),
        ann.post(of(theirs.pk, "confirm_host"), {"fingerprint": "SHA256:x"}, format="json"),
    ]
    assert [answer.status_code for answer in calls] == [404] * 5
    for query in ("search=acme", f"project={world.b1.pk}", "group_by=project"):
        assert "client-b" not in ann.get(f"{LIST}?{query}").content.decode()
    exported = b"".join(ann.get(EXPORT)).decode()
    assert "git.example.com" in exported and "client-b" not in exported
    assert add(ann, world.b1, "git@git.example.com:acme/y.git").status_code == 400
    theirs.refresh_from_db()
    assert theirs.use == "main"


def test_only_manage_source_changes_a_repository(world: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    for role in ("operations", "functional_consultant"):
        reader = api_of(role, role, client=world.a)
        assert reader.get(of(repository.pk)).status_code == 200
        assert refused(reader, world.a1, repository) == [403] * 5


@pytest.mark.parametrize(
    ("role", "offered"),
    [("", True), ("developer", True), ("operations", False), ("functional_consultant", False)],
)
def test_a_projects_tab_offers_add_only_to_who_may_add(  # noqa: F811
    world: Any,  # noqa: F811
    role: str,
    offered: bool,
) -> None:
    api = api_of("person", role, project=world.a1)
    form = api.get("/api/v1/views/tenancy.Project").json()["form"]
    (tab,) = (node for node in form["children"] if node["key"] == "repositories")
    (field,) = tab["children"]
    assert field["related"].get("create", False) is offered
    assert "create" not in field  # what the view declares is not what this person may do


def refused(api: Any, project: Any, repository: Repository) -> list[int]:
    return [
        add(api, project, "git@git.example.com:acme/z.git", use="submodule").status_code,
        api.patch(of(repository.pk), {"use": "submodule"}, format="json").status_code,
        api.post(of(repository.pk, "new_key"), {}, format="json").status_code,
        api.post(
            of(repository.pk, "confirm_host"), {"fingerprint": "SHA256:x"}, format="json"
        ).status_code,
        api.delete(of(repository.pk)).status_code,
    ]


def test_the_permission_counts_only_where_it_was_given(world: Any) -> None:  # noqa: F811
    """A developer of A1 who only reads A2 changes nothing in A2, and nobody changes a project
    through a grant on one of its environments."""
    repository = confirmed(world.a2)
    both = make_user("both")
    grant(both, "developer", project=world.a1)
    grant(both, "operations", project=world.a2)
    assert refused(api_as(both), world.a2, repository) == [403] * 5
    narrow = api_of("narrow", "developer", environment=world.envs["A2-stg"])
    assert narrow.get(of(repository.pk)).status_code == 200
    assert refused(narrow, world.a2, repository) == [403] * 5
    assert api_as(both).get(of(repository.pk)).json()["actions"]["edit"]["allowed"] is False


def test_a_developer_changes_the_assigned_project(world: Any) -> None:  # noqa: F811
    dev = api_of("dev", "developer", project=world.a1)
    made = add(dev, world.a1)
    assert made.status_code == 201, made.content
    pk = made.json()["id"]
    assert dev.patch(of(pk), {"use": "submodule"}, format="json").status_code == 200
    assert dev.patch(of(pk), {"project": world.a2.pk}, format="json").status_code == 400
    assert dev.delete(of(pk)).status_code == 204
    assert not Secret.objects.filter(name=services.key_name(pk)).exists()


def test_a_new_address_takes_the_key_and_the_host_with_it(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    repository = confirmed(world.a1)
    answer = boss.patch(
        of(repository.pk), {"address": "git@other.example.com:acme/x.git"}, format="json"
    )
    assert answer.status_code == 200, answer.content
    repository.refresh_from_db()
    assert (repository.public_key, repository.host_key, repository.offered_host_key) == ("", "", "")
    assert not Secret.objects.filter(name=services.key_name(repository.pk)).exists()
    # Said at once, and nothing but a new key takes it away.
    words = "Has no key; make a new one"
    assert (answer.json()["state_label"], repository.checked_at) == (words, None)
    ticked = boss.patch(of(repository.pk), {"allow_internal": True}, format="json")
    assert ticked.json()["state_label"] == words
    assert services.verify(repository.pk) == "no_key"
    public = {"address": "https://git.example.com/acme/x.git"}
    answer = boss.patch(of(repository.pk), public, format="json")
    assert answer.json()["state_label"] == "Not verified yet"  # it needs no key


def test_what_a_person_does_to_a_repository_writes_one_audit_row(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    repository = confirmed(world.a1)
    Repository.objects.filter(pk=repository.pk).update(offered_host_key=OTHER_HOST_KEY)
    shown = {"fingerprint": services.fingerprint(OTHER_HOST_KEY)}
    done = [
        ("updated", boss.patch(of(repository.pk), {"use": "submodule"}, format="json")),
        ("key_replaced", boss.post(of(repository.pk, "new_key"), {}, format="json")),
        ("host_confirmed", boss.post(of(repository.pk, "confirm_host"), shown, format="json")),
        ("deleted", boss.delete(of(repository.pk))),
    ]
    assert [answer.status_code for _, answer in done] == [200, 200, 200, 204]
    rows = AuditEvent.objects.filter(action__startswith="repository.").order_by("pk")
    assert [row.action for row in rows if row.action != "repository.created"] == [
        f"repository.{name}" for name, _ in done
    ]


def test_the_tick_is_an_input_only_for_an_administrator(world: Any) -> None:  # noqa: F811
    def tick(api: Any) -> Any:
        form = api.get("/api/v1/views/source.Repository").json()["form"]
        (group,) = (node for node in form["children"] if node["key"] == "details")
        return next(node for node in group["children"] if node["field"] == "allow_internal")

    assert tick(api_of("boss"))["input"]["type"] == "checkbox"
    assert "input" not in tick(api_of("dev", "developer", project=world.a1))


def test_a_project_shows_its_repositories_without_its_own_name(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    listed = boss.get("/api/v1/views/source.Repository").json()["list"]["children"]
    (project,) = (node for node in listed if node["field"] == "project_name")
    assert not project.get("optional")
    form = boss.get("/api/v1/views/tenancy.Project").json()["form"]
    (tab,) = (node for node in form["children"] if node["key"] == "repositories")
    columns = [node["field"] for node in tab["children"][0]["related"]["list"]["children"]]
    assert "address" in columns and "project_name" not in columns


def test_each_repository_has_a_mark_of_its_own_which_shows_nowhere(world: Any) -> None:  # noqa: F811
    """It says whose copy lies in the Git service, so a new address needs a new one."""
    boss = api_of("boss")
    one = Repository.objects.get(pk=add(boss, world.a1).json()["id"])
    other = Repository.objects.get(pk=add(boss, world.b1).json()["id"])
    assert len(one.mark) == len(other.mark) == 32 and one.mark != other.mark
    renamed = boss.patch(of(one.pk), {"use": "submodule"}, format="json")
    assert Repository.objects.get(pk=one.pk).mark == one.mark
    answers = [renamed, boss.get(of(one.pk)), boss.get(LIST), boss.get(EXPORT)]
    assert one.mark not in "".join(b"".join(a).decode(errors="replace") for a in answers)
    moved = boss.patch(of(one.pk), {"address": "git@git.example.com:acme/y.git"}, format="json")
    assert moved.status_code == 200, moved.content
    assert Repository.objects.get(pk=one.pk).mark != one.mark


def test_only_an_administrator_allows_a_private_address(  # noqa: F811
    world: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    names["git.example.com"] = names["db.example.com"] = PRIVATE_IP
    boss, dev = api_of("boss"), api_of("dev", "developer", project=world.a1)
    without = add(dev, world.a1)
    assert without.status_code == 400
    assert "An administrator can tick 'Private address allowed'." in without.json()["address"][0]
    assert add(dev, world.a1, allow_internal=True).status_code == 400
    assert not Repository.objects.exists()
    pk = add(boss, world.a1, allow_internal=True).json()["id"]
    # The tick was given for that host: a developer cannot take it to another one.
    moved = {"address": "git@db.example.com:x.git"}
    assert dev.patch(of(pk), moved, format="json").status_code == 400
    assert dev.patch(of(pk), {**moved, "allow_internal": True}, format="json").status_code == 400
    assert dev.patch(of(pk), {"use": "submodule"}, format="json").status_code == 200
    names["db.example.com"] = "93.184.215.14"
    assert dev.patch(of(pk), moved, format="json").status_code == 200
    assert Repository.objects.get(pk=pk).allow_internal is False


def test_a_project_has_one_main_repository_and_each_place_once(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    assert add(boss, world.a1).status_code == 201
    second = add(boss, world.a1, "git@git.example.com:acme/y.git")
    assert second.status_code == 400
    said = "This project already has a main repository. Choose Submodule."
    assert second.json() == {"use": [said]}  # at its field
    again = add(boss, world.a1, "https://git.example.com/acme/x", use="submodule")
    assert again.status_code == 400
    assert again.json() == {"address": ["This project already has this repository."]}
    assert add(boss, world.a2).status_code == 201  # another project may have the same one


@pytest.mark.parametrize("path", ["acme/%00x.git", "a" * 501])
def test_a_path_the_database_cannot_hold_is_refused(world: Any, path: str) -> None:  # noqa: F811
    boss = api_of("boss")
    pk = confirmed(world.a1).pk
    address = f"https://git.example.com/{path}"
    assert add(boss, world.a2, address).status_code == 400
    assert boss.patch(of(pk), {"address": address}, format="json").status_code == 400


def test_the_page_of_a_branch_is_refused_at_the_address(world: Any) -> None:  # noqa: F811
    answer = add(api_of("boss"), world.a1, "https://git.example.com/acme/x/-/tree/19.0")
    assert answer.status_code == 400
    assert "git@git.example.com:acme/x if it is private" in answer.json()["address"][0]


def test_deleting_the_modules_data_leaves_no_key_and_every_project(world: Any) -> None:  # noqa: F811
    keys = [services.key_name(confirmed(project).pk) for project in (world.a1, world.b1)]
    vault.store(None, "somebody-elses", "x")
    kept = Project.objects.count(), Environment.objects.count()
    assert Secret.objects.filter(name__in=keys).count() == 2
    with connection.cursor() as cursor:  # in one transaction with the rows above
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    migrate_to_zero("source")
    assert Repository._meta.db_table not in connection.introspection.table_names()
    assert not Secret.objects.filter(name__contains="source.").exists()
    assert Secret.objects.filter(name="somebody-elses").exists()
    assert (Project.objects.count(), Environment.objects.count()) == kept


def test_the_key_name_is_reserved_and_the_key_goes_with_its_repository(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    repository = confirmed(world.a1)
    name = services.key_name(repository.pk)
    assert name == f"shiso:source.repository.{repository.pk}"
    assert boss.delete(of(repository.pk)).status_code == 204
    assert not Secret.objects.filter(name=name).exists()


def test_a_new_key_stands_in_sight_when_the_state_asks_for_one(world: Any) -> None:  # noqa: F811
    form = api_of("boss").get("/api/v1/views/source.Repository").json()["form"]
    header = form["children"][0]["children"]
    shown = {b["kind"]: b["visible"] for b in header if b.get("action") == "new_key"}
    asked = ["no_key", "key_writes"]
    assert shown == {
        "primary": ["!", ["state", "not in", asked]],
        "menu": ["!", ["state", "in", asked]],
    }
