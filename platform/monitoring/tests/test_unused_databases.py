"""A client that left the server: no service there uses its database any more. For 30 days its
visitors may still be in the web proxy's log, as those of a removed site, and those lines stay with
whoever may read that client. Also which parts of a scan the log waits for."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import RoleCapability
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world  # noqa: F401
from discovery.ingest import ingest
from discovery.models import Resource, Scan
from fleet.tests.agents_helpers import make_host, make_operation
from monitoring.logs import sources
from monitoring.tests import test_sites_gone
from monitoring.tests.test_logs import PATHS, people  # noqa: F401
from monitoring.tests.test_proxy_log_since import agent as agent  # noqa: F401
from monitoring.tests.test_proxy_users import found, odoo
from monitoring.tests.test_sites_gone import B_SITE, REMOTE, TWO, hand_over
from monitoring.tests.test_sites_gone import ago as ago  # noqa: F401
from monitoring.tests.test_sites_gone import server as server  # noqa: F401

pytestmark = pytest.mark.django_db
A_ONLY = {"odoos": TWO["odoos"][:1]}
# what says nothing about who visits a site, and what may hide somebody who does
HARMLESS = [
    "odoo_files.addons",
    "odoo_files.releases",
    "edge.certificates",
    "edge.cron",
    "edge.timers",
]
NEEDED = [
    "systemd.units",
    "systemd.cmdline",
    "compose.docker",
    "odoo_files.configs",
    "odoo_files.filestores",  # their names are the names of databases
    "edge.nginx",
    "edge.something_new",
]


@pytest.fixture
def denied(monkeypatch) -> set[str]:
    """The probes that the helper refuses, for every scan from now on."""
    refused: set[str] = set()

    def without(*sites: Any, **more: Any) -> Any:
        data = found(*sites, **more)
        for name in refused:
            task, _, probe = name.partition(".")
            data[f"discover.{task}"]["probes"][probe] = {"status": "denied"}
        return data

    monkeypatch.setattr(test_sites_gone, "found", without)
    return refused


def database(name: str = "b") -> Resource:
    return Resource.objects.get(kind="database", name=name)


# ------------------------------------------------------------------------------- the 30 days
@pytest.mark.parametrize("adopt", [True, False])
def test_a_database_that_no_service_uses_closes_the_log_for_30_days(server, ago, adopt):  # noqa: F811
    s = server()
    s.adopt = adopt
    ago(41)
    s.scan(**TWO)
    Resource.objects.exclude(name="b.service").update(state="adopted")
    assert not s.open()
    for day, is_open in ((40, False), (39, False), (20, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert s.open(*PATHS) is is_open, day
    # counted back from day 9.9: they ended 0.1 days before it
    assert s.days(35, 15, 0.2, 0.05) == ["day 0.05"]
    assert len(s.days(35, 15, 0.2, 0.05, who=s.admin)) == 4
    ago(0)
    s.scan(**A_ONLY)
    assert s.days(26, 11.1, 9.9) == ["day 9.9"]  # it does not move along


@pytest.mark.parametrize("how", ["stopped", "rejected", "database rejected"])
def test_that_holds_however_the_service_went(server, ago, how):  # noqa: F811
    s = server()
    ago(41)
    s.scan(**TWO)
    service = Resource.objects.filter(kind="runtime", name="b.service")
    if how == "stopped":  # systemd lists no stopped service, so nobody knows whether it is there
        service.update(status={"active_state": "inactive"})
    elif how == "rejected":
        service.update(state="rejected")
    else:
        Resource.objects.filter(pk=database().pk).update(state="rejected")
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert s.open() is is_open, day


def test_a_database_that_a_running_service_does_not_name_any_more_is_unused_too(server, ago):  # noqa: F811
    s = server()
    b = {**odoo("b", http_port="9069"), "databases": ["a2"]}
    s.owners["a2"] = s.env
    ago(41)
    s.scan(**TWO)
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(odoos=(TWO["odoos"][0], b))
        Resource.objects.get(name="b.service").relations_out.filter(kind="serves").update(
            basis="administrator"
        )
        assert s.open() is is_open, day


@pytest.mark.parametrize("missed", ["odoo_files.configs", "odoo_files.filestores"])
def test_the_30_days_begin_with_a_scan_that_would_have_seen_it(server, ago, denied, missed):  # noqa: F811
    s = server()
    ago(80)
    s.scan(**TWO)
    denied.add(missed)
    for early in (79, 60, 41):
        ago(early)
        s.scan(**A_ONLY)
        assert not s.open()
    denied.clear()
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert s.open() is is_open, day


def test_a_folder_of_add_ons_nobody_may_open_does_not_hold_them_up(server, ago, denied):  # noqa: F811
    s = server()
    denied.update(HARMLESS)
    ago(41)
    s.scan(**TWO)
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert s.open() is is_open, day


# --------------------------------------------------------------------------- whose it was
def test_it_stays_whose_it_was_when_it_is_assigned_to_somebody_else(server, ago):  # noqa: F811
    s = server()
    ago(60)
    s.scan(**TWO)
    ago(40)
    s.scan(**A_ONLY)
    hand_over(s, s.env)
    for day in (39, 20, 10.1):
        ago(day)
        s.scan(**A_ONLY)
        assert not s.open(), day
    ago(0)
    s.scan(**A_ONLY)
    assert s.days(50, 25, 10.1, 9.9) == ["day 9.9"]


def test_one_that_nobody_had_assigned_counts_for_30_days_also_once_it_is_client_a_s(server, ago):  # noqa: F811
    """The service that used it is gone, so nobody can say any more whose it was."""
    s = server()
    s.owners["b"] = None
    ago(41)
    s.scan(**TWO)
    ago(40)
    s.scan(**A_ONLY)
    hand_over(s, s.env)
    assert not s.open()
    for day, is_open in ((10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert s.open() is is_open, day


def test_client_a_s_own_service_that_was_away_begins_no_new_time(server, ago):  # noqa: F811
    s = server()
    s.owners["b"] = s.env
    for day, there in ((60, TWO), (40, A_ONLY), (20, TWO), (0, TWO)):
        ago(day)
        s.scan(**there)
        assert s.open(), day
    assert s.days(50, 25, 1) == ["day 50", "day 25", "day 1"]


def test_one_that_is_used_again_by_somebody_else_begins_a_new_time(server, ago):  # noqa: F811
    s = server()
    for day, there in ((60, TWO), (45, A_ONLY)):
        ago(day)
        s.scan(**there)
    hand_over(s, s.env)
    ago(5)
    s.scan(**TWO)
    assert not s.open()  # the service that is back may still be client B's
    hand_over(s, s.env)
    ago(0)
    s.scan(**TWO)
    assert s.days(50, 25, 5.1, 4.9) == ["day 4.9"]


def test_a_client_that_comes_back_closes_the_log_until_it_has_left_for_30_days_again(server, ago):  # noqa: F811
    s = server()
    for day, there, is_open in (
        (90, TWO, False),
        (89, A_ONLY, False),
        (58, A_ONLY, True),
        (45, TWO, False),
        (40, A_ONLY, False),
        (10.1, A_ONLY, False),
        (9.9, A_ONLY, True),
    ):
        ago(day)
        s.scan(**there)
        assert s.open() is is_open, day
    assert s.days(40, 32, 15, 0.2, 0.05) == ["day 0.05"]


def test_a_service_on_another_server_does_not_keep_the_log_of_this_one_closed(server, ago):  # noqa: F811
    """Client B moved to another server and kept its database, which is on a third one."""
    s = server()
    b = odoo("b", http_port="9069", db_host=REMOTE)
    other = make_host("other")

    def scan_the_other() -> None:
        ingest(Scan.objects.create(operation=make_operation(), host=other), found(odoos=(b,)))

    ago(41)
    s.scan(odoos=(TWO["odoos"][0], b))
    for day, is_open in ((40, False), (25, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        scan_the_other()
        s.assign()
        assert s.open() is is_open, day
    assert s.days(15, 0.2, 0.05) == ["day 0.05"]


# ------------------------------------------------------------------ nobody ever said whose it was
def take(s: Any) -> None:
    """Client A's developer, whose role may adopt databases, says that `b` is client A's."""
    RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
        level="assigned"
    )
    url = f"/api/v1/models/discovery.resource/{database().pk}/actions/accept"
    r = s.person.post(url, {"environment": s.env.pk}, format="json")
    assert r.status_code == 200, r.content
    s.owners["b"] = s.env


@pytest.fixture
def unknown(server, ago):  # noqa: F811
    """A server where a service and its database, `b`, were never accepted nor assigned."""
    s = server()
    s.adopt, s.owners["b"] = False, None
    ago(60)
    s.scan(**TWO)
    Resource.objects.filter(host=s.host).exclude(name__startswith="b").update(state="adopted")
    ago(41)
    s.scan(**TWO)
    assert not s.open()
    return s


@pytest.mark.parametrize("order", ["gone, taken", "taken, gone"])
def test_what_nobody_was_known_to_have_counts_as_somebody_else_s(unknown, ago, order):  # noqa: F811
    s = unknown
    if order == "taken, gone":
        take(s)
        assert not s.open()
    ago(40)
    s.scan(**A_ONLY)
    if order == "gone, taken":
        assert not s.open()
        take(s)
    assert not s.open(*PATHS)
    for day, is_open in ((39, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert s.open(*PATHS) is is_open, day
    assert s.days(50, 40.5, 25, 0.2, 0.05) == ["day 0.05"]


def test_a_service_without_a_database_that_nobody_accepted_counts_too(server, ago):  # noqa: F811
    s = server()
    s.adopt = False
    b = {**odoo("b", http_port="9069"), "databases": []}
    ago(41)
    s.scan(odoos=(TWO["odoos"][0], b))
    Resource.objects.exclude(name="b.service").update(state="adopted")
    assert not s.open()
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(**A_ONLY)
        assert Resource.objects.get(name="b.service").state == "gone"
        assert s.open() is is_open, day


def test_one_that_is_back_and_confirmed_shows_only_what_was_written_since(unknown, ago):  # noqa: F811
    s = unknown
    ago(40)
    s.scan(**A_ONLY)
    ago(5)
    s.scan(**TWO)
    hand_over(s, s.env, "accept")
    ago(4)
    s.scan(**TWO)
    assert s.open()
    ago(0)
    s.scan(**TWO)
    assert s.days(50, 25, 5.1, 4.9) == ["day 4.9"]


# --------------------------------------------------------------------------- who reads it
@pytest.mark.parametrize("day", [20, 5])
def test_who_reads_the_log_while_the_30_days_run_and_after(server, people, world, ago, day):  # noqa: F811
    s = server()
    ago(41)
    s.scan(**TWO)
    ago(40)
    s.scan(**A_ONLY)
    ago(day)
    s.scan(**A_ONLY)
    s.env, own = world.envs["A1-stg"], day == 5
    assert (s.read().status_code == 200) is own
    assert s.read(s.admin).status_code == 200
    assert s.read(api_as(people["fc"])).status_code == 404  # no consultant reads a log
    assert s.read(api_as(people["b"])).status_code == 404  # nor whoever has the other client only
    s.env = world.envs["B1-stg"]
    for who in ("a", "fc"):
        assert s.read(api_as(people[who])).status_code == 404


def test_the_logs_tab_says_until_when_and_names_nobody(server, world, ago):  # noqa: F811
    s = server()
    page = f"/api/v1/models/tenancy.environment/{s.env.pk}"

    def notice(who: Any = None) -> Any:
        return (who or s.person).get(page).json()["logs"].get("notice")

    ago(41)
    s.scan(**TWO)
    assert notice() is None  # nobody knows until when
    ago(40)
    s.scan(**A_ONLY)
    end = timezone.now() + timedelta(days=30)
    said = notice()
    assert f"{end.day} {end:%B %Y}" in said and "administrators" in said and "database" in said
    for name in ("b.test", "b.service", world.b.name, str(world.envs["B1-stg"])):
        assert name not in said
    assert notice(s.admin) is None


# ------------------------------------------------ what the scan must have been able to read
@pytest.mark.parametrize("probe", HARMLESS)
def test_what_says_nothing_about_visitors_may_be_unread(server, denied, probe):  # noqa: F811
    s = server()
    denied.add(probe)
    s.scan()
    assert s.open()


@pytest.mark.parametrize("probe", NEEDED)
def test_what_may_hide_a_visitor_closes_the_log(server, denied, probe):  # noqa: F811
    s = server()
    denied.update([probe, *HARMLESS])
    s.scan()
    assert not s.open()


def test_a_server_without_docker_may_have_an_unread_folder_too(server, denied):  # noqa: F811
    s = server()
    denied.update(HARMLESS)
    s.scan(docker="unsupported")
    assert s.open()


def test_a_site_of_client_b_still_closes_the_log_with_an_unread_folder(server, denied):  # noqa: F811
    s = server()
    denied.update(HARMLESS)
    s.scan(B_SITE, **TWO)
    assert not s.open()
    assert None not in sources.proxy_users(s.host.pk)
