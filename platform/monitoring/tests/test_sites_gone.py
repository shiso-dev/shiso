"""A site that was removed from the web proxy: its address leads to the server for a while longer,
so its visitors are still in the proxy's log. They belong to the client whose site it was, for 30
days after the scans knew that it was gone, and those lines stay theirs."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world  # noqa: F401
from discovery import visitors
from discovery.ingest import ingest
from discovery.models import Relation, Resource, Scan
from discovery.models.resource import UNCONFIRMED
from fleet.agents.models import Agent as FleetAgent
from fleet.tests.agents_helpers import make_host, make_operation
from monitoring.logs import sources
from monitoring.tests.test_logs import PATHS, people  # noqa: F401
from monitoring.tests.test_proxy_log_since import KINDS, OTHER, Agent, Shop, line
from monitoring.tests.test_proxy_log_since import agent as agent  # noqa: F401
from monitoring.tests.test_proxy_users import A, found, odoo, scan, site

pytestmark = pytest.mark.django_db
Ago = Callable[[float], None]
REMOTE = "8.8.4.4"  # a PostgreSQL server on another machine, one for every server that names it
B = ["127.0.0.1:9069"]


@pytest.fixture
def ago(monkeypatch) -> Ago:
    """From here on it is so many days ago."""
    real = timezone.now

    def move(days: float) -> None:
        monkeypatch.setattr(timezone, "now", lambda: real() - timedelta(days=days))

    return move


class Server(Shop):
    """The server of client A, where somebody else had a site too."""

    owners: dict[str, Any]
    adopt = True

    def scan(self, *others: dict[str, Any], gap: bool = False, **more: Any) -> datetime:
        """Without a `gap` the scans since the last one named here saw what that one saw."""
        before = timezone.now()
        last = Scan.objects.filter(host=self.host).order_by("pk").last()
        if last and not gap:
            Scan.objects.filter(pk=last.pk).update(finished_at=before - timedelta(minutes=1))
        scan(self.host, found(self.good, *others, **{**self.more, **more}))
        self.assign()
        return before

    def assign(self) -> None:
        if self.adopt:
            found_now = Resource.objects.filter(state="candidate")
            found_now.update(state="adopted")
        for name, env in self.owners.items():
            Resource.objects.filter(kind="database", name=name).update(environment=env)

    def open(self, *routes: str) -> bool:
        """Whether client A's developer reads the proxy's log, on each of these routes alike."""
        self.write(line(timezone.now() + timedelta(seconds=1), "now"))
        codes = {self.read(route=route).status_code for route in routes or ["/logs/"]}
        assert codes in ({200}, {404}), codes
        assert self.read(self.admin).status_code == 200
        return codes == {200}

    def days(self, *days_ago: float, who: Any = None) -> list[str]:
        """Of a log with one line for each of these days, the ones this person gets."""
        now = timezone.now()
        self.write(*(line(now - timedelta(days=d), f"day {d}") for d in days_ago))
        r = self.read(who)
        assert r.status_code == 200, r.content
        return [x["text"] for x in r.json()["lines"]]


@pytest.fixture
def server(world, people, agent):  # noqa: F811
    def make(kind: str = "nginx") -> Server:
        env = world.envs["A1-stg"]
        made = Server(env, people["a"], people["admin"], kind, agent)
        made.owners = {"a": env, "b": world.envs["B1-stg"]}
        return made

    return make


# ------------------------------------------------------------------------- somebody else's site
@pytest.mark.parametrize("adopt", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_the_visitors_of_a_removed_site_stay_its_owners_for_30_days(server, ago, kind, adopt):
    s = server(kind)
    s.scan()
    s.adopt = adopt
    ago(41)
    s.scan(s.other())
    assert not s.open()
    for day, is_open in ((40, False), (39, False), (20, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan()
        assert s.open(*PATHS) is is_open, day


def test_the_lines_of_those_30_days_stay_with_administrators(server, ago):
    s = server()
    ago(42)
    s.scan(s.other())
    ago(41)
    s.scan()
    ago(1)
    s.scan()
    assert s.days(45, 25, 10.1, 9.9, 1) == ["day 9.9", "day 1"]
    assert len(s.days(45, 25, 10.1, 9.9, 1, who=s.admin)) == 5
    ago(0)
    s.scan()
    assert s.days(26, 11.1, 10.9) == ["day 10.9"]  # it does not move along


def test_the_error_log_without_a_zone_counts_a_day_later_there_too(server, ago):
    s = server()
    ago(41)
    s.scan(s.other())
    ago(40)
    s.scan()
    ago(0)
    s.scan()
    now = timezone.now()
    s.write(*(line(now - timedelta(days=d), f"2026/12/22 10:00:00 {d}") for d in (9.5, 8.9)))
    assert s.texts(source="proxy_error") == ["2026/12/22 10:00:00 8.9"]


def test_the_30_days_begin_when_a_scan_knows_that_the_site_is_gone(server, ago):
    """After a gap nobody can tell when it was removed: perhaps a moment ago."""
    s = server()
    ago(80)
    s.scan(s.other())
    ago(50)
    Scan.objects.create(
        operation=make_operation(), host=s.host, state="failed", finished_at=timezone.now()
    )
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan(gap=True)
        assert s.open() is is_open, day


@pytest.mark.parametrize(
    "missed", [{"unread": ["/srv/b.conf"]}, {"truncated": True}, {"status": "error"}]
)
def test_a_scan_that_read_the_proxy_in_part_does_not_begin_them(server, ago, missed):
    s = server()
    ago(80)
    s.scan(s.other())
    for early in (79, 60, 41):  # it may still be there, in what was not read
        ago(early)
        s.scan(**missed)
        assert not s.open()
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan()
        assert s.open() is is_open, day


def test_a_scan_that_read_the_proxy_in_part_does_not_begin_them_again(server, ago):
    s = server()
    ago(41)
    s.scan(s.other())
    ago(40)
    s.scan()
    ago(9.9)
    s.scan(unread=["/srv/x.conf"])
    assert not s.open()
    ago(9.8)
    s.scan()
    assert s.open()


def test_a_rejected_site_that_is_removed_counts_for_30_days_too(server, ago):
    s = server()
    ago(41)
    s.scan(s.other())
    Resource.objects.filter(kind="route", name="b.test").update(state="rejected")
    for day, is_open in ((40, False), (10.1, False), (9.9, True)):
        ago(day)
        s.scan()
        assert s.open() is is_open, day
    assert s.days(25, 0.05) == ["day 0.05"]
    assert Resource.objects.get(kind="route", name="b.test").state == "rejected"


# ------------------------------------------------------------------- whose site it was at the end
def test_a_site_that_moved_to_somebody_else_and_is_removed_was_theirs(server, ago):
    s = server()
    ago(3)
    s.scan(s.other(upstreams=A))
    assert s.open()
    ago(2)
    s.scan(s.other())
    ago(1)
    s.scan()
    assert not s.open()


def test_a_site_that_moved_to_client_a_and_is_removed_was_a_s(server, ago):
    s = server()
    ago(3)
    s.scan(s.other())
    ago(2)
    s.scan(s.other(upstreams=A))
    ago(1)
    s.scan()
    assert s.open()


def test_a_site_that_comes_back_belongs_to_whom_it_leads_to_now(server, ago):
    s = server()
    ago(20)
    s.scan(s.other())
    ago(19)
    s.scan()
    ago(10)
    s.scan(s.other(upstreams=A))  # client A has the name now
    ago(0)
    s.scan(s.other(upstreams=A))
    assert s.days(15, 10.1, 9.9) == ["day 9.9"]


def test_a_site_that_comes_back_and_is_removed_again_begins_new_30_days(server, ago):
    s = server()
    for day, sites, is_open in (
        (60, [s.other()], False),
        (59, [], False),
        (41, [s.other()], False),
        (40, [], False),
        (28.9, [], False),  # 30 days after the first time
        (10.1, [], False),
        (9.9, [], True),
    ):
        ago(day)
        s.scan(*sites)
        assert s.open() is is_open, day


def test_a_renamed_site_counts_under_its_old_name_too(server, ago):
    s = server()
    ago(3)
    s.scan(s.other("b.test"))
    ago(2)
    s.scan(s.other("new.test", upstreams=A))  # only the name is new, or the name went elsewhere
    assert not s.open()
    ago(1)
    s.scan(s.other("new.test", upstreams=A))
    assert not s.open()


def shared_database(world: Any, name: str = "b") -> dict[str, Any]:  # noqa: F811
    """An Odoo of client B whose database is on another machine, first found by another server: the
    database is not one of this server's."""
    b = odoo("b", http_port="9069", db_host=REMOTE)
    other = make_host("other")
    ingest(Scan.objects.create(operation=make_operation(), host=other), found(odoos=(b,)))
    return b


def test_the_service_behind_a_removed_site_may_run_for_somebody_else_now(server, world, ago):  # noqa: F811
    s = server()
    a, b = odoo("a", http_port="8069"), shared_database(world)
    b_site = site("b.test", upstreams=B)
    ago(41)
    s.scan(b_site, odoos=(a, b))
    assert sources.proxy_users(s.host.pk) == {s.env.pk, world.envs["B1-stg"].pk}
    ago(40)
    s.owners["a2"] = s.env
    for day in (40, 39):
        ago(day)
        s.scan(odoos=(a, {**odoo("b", http_port="9069"), "databases": ["a2"]}))
        Relation.objects.filter(kind="serves").update(basis="administrator")
    assert sources.proxy_users(s.host.pk) == {s.env.pk, world.envs["B1-stg"].pk}
    assert not s.open()
    ago(9)
    s.scan(odoos=(a, {**odoo("b", http_port="9069"), "databases": ["a2"]}))
    assert s.days(25, 0.5) == ["day 0.5"]


def test_whoever_may_read_both_clients_reads_all_of_it(server, world, people, ago):  # noqa: F811
    s = server()
    a, b = odoo("a", http_port="8069"), shared_database(world)
    grant(people["a"], "developer", client=world.b)
    ago(41)
    s.scan(site("b.test", upstreams=B), odoos=(a, b))
    ago(40)
    s.scan(odoos=(a, b))
    assert s.open()
    ago(0)
    s.scan(odoos=(a, b))
    assert s.days(41, 25, 5) == ["day 25", "day 5"]


def test_a_removed_site_whose_odoo_is_gone_too_is_anybodys(server, world, ago):  # noqa: F811
    s = server()
    a, b = odoo("a", http_port="8069"), shared_database(world)
    ago(3)
    s.scan(site("b.test", upstreams=B), odoos=(a, b))
    for day in (2, 1):
        ago(day)
        s.scan(odoos=(a,))
        assert not s.open()
    s.owners["b"] = s.env  # the same name on the same server is client A's now
    s.assign()
    assert None in sources.proxy_users(s.host.pk)


@pytest.mark.parametrize("state", ["adopted", "rejected"])
def test_that_holds_when_an_administrator_assigns_the_database_again(server, world, ago, state):  # noqa: F811
    s = server()
    a, b = odoo("a", http_port="8069"), shared_database(world)
    ago(3)
    s.scan(site("b.test", upstreams=B), odoos=(a, b))
    Resource.objects.filter(kind="runtime", name="b.service", host=s.host).update(state=state)
    ago(2)
    s.scan(odoos=(a,))
    database = Resource.objects.get(kind="database", name="b")
    url = f"/api/v1/models/discovery.resource/{database.pk}/actions/edit"
    assigned = s.admin.post(url, {"environment": s.env.pk}, format="json")
    assert assigned.status_code == 200, assigned.content
    s.owners["b"] = s.env
    ago(1)
    s.scan(odoos=(a,))
    assert None in sources.proxy_users(s.host.pk)


def test_a_removed_site_whose_databases_were_unknown_is_anybodys(server, ago):
    s = server()
    a, b = odoo("a", http_port="8069"), odoo("b", http_port="9069", config="denied")
    ago(3)
    s.scan(site("b.test", upstreams=B), odoos=(a, b))
    s.owners["b"] = s.env
    for day in (2, 1):
        ago(day)
        s.scan(odoos=(a, odoo("b", http_port="9069")))
        Relation.objects.filter(kind="serves").update(basis="administrator")
    assert not s.open()


# ----------------------------------------------------------- a site that comes back somewhere else
@pytest.mark.parametrize("first", [A, OTHER["upstreams"]])
@pytest.mark.parametrize("back", [35, 5])
def test_a_site_that_comes_back_begins_a_new_time_in_every_proxy(server, ago, back, first):
    """Client B's site was Nginx's and Caddy got its ports; then the name is client A's in Nginx,
    at once or after a scan that did not know whose it was."""
    s = server("caddy")
    ago(60)
    s.scan()
    ago(42)
    s.scan(site("b.test", "nginx", **OTHER))
    ago(41)
    s.scan()
    ago(back)
    s.scan(site("b.test", "nginx", upstreams=first))
    ago(back - 1)
    s.scan(site("b.test", "nginx", upstreams=A))
    ago(0)
    s.scan(site("b.test", "nginx", upstreams=A))
    assert s.days(50, 38, back + 0.1, 1) == ["day 1"]


# ------------------------------------------------------- the database is assigned to somebody else
def hand_over(s: Server, env: Any, action: str = "edit") -> None:
    """An administrator says whose database `b` is from now on (None: nobody's)."""
    database = Resource.objects.get(kind="database", name="b")
    url = f"/api/v1/models/discovery.resource/{database.pk}/actions/{action}"
    r = s.admin.post(url, {"environment": env.pk} if env else {}, format="json")
    assert r.status_code == 200, r.content
    s.owners["b"] = env


TWO = {"odoos": (odoo("a", http_port="8069"), odoo("b", http_port="9069"))}
B_SITE = site("b.test", upstreams=B)


def test_a_removed_site_stays_whose_it_was_when_its_database_is_assigned_again(server, ago):
    s = server()
    for day, sites in ((60, []), (42, [B_SITE]), (41, [])):
        ago(day)
        s.scan(*sites, **TWO)
    ago(20)
    s.scan(**TWO)
    hand_over(s, s.env)
    assert not s.open()  # before the next scan
    ago(19)
    s.scan(**TWO)
    assert not s.open()
    ago(0)
    s.scan(**TWO)
    assert s.days(41.5, 25, 11.1, 10.9, 1) == ["day 10.9", "day 1"]


def test_also_when_that_happens_between_the_last_scan_with_the_site_and_the_next(server, ago):
    s = server()
    for day, sites in ((60, []), (42, [B_SITE]), (41.5, [B_SITE])):
        ago(day)
        s.scan(*sites, **TWO)
    hand_over(s, s.env)
    ago(41)
    s.scan(**TWO)
    assert not s.open()
    ago(0)
    s.scan(**TWO)
    assert s.days(41.7, 25, 11.1, 10.9) == ["day 10.9"]


@pytest.mark.parametrize("both_gone", [True, False])
def test_also_when_its_odoo_was_gone_and_the_same_names_are_there_again(server, ago, both_gone):
    s = server()
    only_a = {"odoos": TWO["odoos"][:1]}
    for day, sites, odoos in (
        (60, [], TWO),
        (42, [B_SITE], TWO),
        (41, [], only_a if both_gone else TWO),
        (40, [], only_a),
        (30, [], TWO),
    ):
        ago(day)
        s.scan(*sites, **odoos)
    hand_over(s, s.env)
    ago(29)
    s.scan(**TWO)
    assert not s.open()
    ago(0)
    s.scan(**TWO)
    assert s.days(41.5, 35, 11.1, 10.9) == ["day 10.9"]


def test_a_live_site_whose_database_is_assigned_to_somebody_else_begins_a_new_time(server, ago):
    s = server()
    for day in (42, 10):
        ago(day)
        s.scan(B_SITE, **TWO)
    hand_over(s, s.env)
    assert not s.open()  # until a scan begins the new time
    ago(9)
    s.scan(B_SITE, **TWO)
    ago(0)
    s.scan(B_SITE, **TWO)
    assert s.days(25, 9.1, 8.9) == ["day 8.9"]


def test_also_when_it_was_nobodys_in_between(server, ago):
    s = server()
    for day in (42, 10):
        ago(day)
        s.scan(B_SITE, **TWO)
    hand_over(s, None, "unadopt")
    s.adopt = False
    for day in (9, 8):
        ago(day)
        s.scan(B_SITE, **TWO)
        assert not s.open()
    hand_over(s, s.env, "accept")
    assert not s.open()
    ago(7)
    s.scan(B_SITE, **TWO)
    ago(0)
    s.scan(B_SITE, **TWO)
    assert s.days(25, 8.5, 7.1, 6.9) == ["day 6.9"]


def test_also_when_nobody_had_confirmed_whose_the_service_was(server, ago):
    """As after client B's own people took the database: the service may be another client's."""
    s = server()
    for day in (42, 41, 10):
        ago(day)
        s.scan(B_SITE, **TWO)
        Relation.objects.filter(kind="serves", target__name="b").update(basis=UNCONFIRMED)
        assert not s.open()
    hand_over(s, s.env)
    assert not s.open()
    ago(9)
    s.scan(B_SITE, **TWO)
    ago(0)
    s.scan(B_SITE, **TWO)
    assert s.days(25, 9.1, 8.9) == ["day 8.9"]


def test_a_database_that_is_assigned_for_the_first_time_begins_none(server, ago):
    s = server()
    s.owners["b"] = None
    for day in (42, 41):
        ago(day)
        s.scan(B_SITE, **TWO)
        assert not s.open()
    hand_over(s, s.env)
    ago(0)
    s.scan(B_SITE, **TWO)
    assert s.days(43, 25, 1) == ["day 25", "day 1"]


def test_whose_a_site_was_is_never_taken_from_what_the_server_sends(server, ago):
    s = server()
    said = {"visitors": [s.env.pk], "absent": "2020-01-01T00:00:00+00:00", "behind": []}
    ago(41)
    s.scan(s.other(**OTHER, **said, status=said))
    assert not s.open()
    ago(40)
    s.scan()
    assert not s.open()


# ---------------------------------------------------------------------------------- the clock
def test_a_clock_that_was_wrong_once_does_not_close_the_log_for_longer(server, ago):
    s = server()
    ago(100)
    s.scan(s.other())
    for day, ahead in ((99, 365), (98, 0), (0, 0)):
        FleetAgent.objects.filter(host=s.host).update(clock_skew_ms=-ahead * 86400 * 1000)
        ago(day)
        s.scan()
    assert s.open()
    assert s.days(80, 69.1, 68.9) == ["day 68.9"]


def test_a_clock_that_is_ahead_moves_the_end_of_the_30_days_along(server, ago):
    """A visitor of the fifth day was written with a time 60 days later."""
    s = server()
    for day, ahead in ((42, 0), (41, 0), (36, 60), (0, 60)):
        FleetAgent.objects.filter(host=s.host).update(clock_skew_ms=-ahead * 86400 * 1000)
        ago(day)
        s.scan(*([s.other()] if day == 42 else []))
    assert s.days(36 - 60, 1 - 60) == [f"day {1 - 60}"]


@pytest.mark.parametrize("asked", [{}, {"days": (-23.5, -24.5)}, {"days": (-30, -31)}])
def test_no_line_is_shown_whose_time_is_still_to_come(server, ago, asked):
    """It was written while the clock was wrong, and nobody can tell when."""
    s = server()
    for day in (42, 41, 0):
        ago(day)
        s.scan(*([s.other()] if day == 42 else []))
    now = timezone.now()
    since, until = (int((now - timedelta(days=d)).timestamp()) for d in asked.get("days", (1, 0)))
    s.write(line(now + timedelta(days=24), "24 days ahead"), line(now, "now"))
    q = {"since": since, "until": until} if asked else {}
    assert "24 days ahead" not in s.texts(**q)
    sent = s.agent.asked[-1]
    assert sent["since"] <= sent["until"] if "until" in sent else True
    assert sent.get("until", 0) <= int(now.timestamp()) + 400
    assert len(s.read(s.admin).json()["lines"]) == 2


# ---------------------------------------------------------------------------- what is said and paid
def test_the_logs_tab_says_until_when_a_removed_site_closes_the_log(server, world, ago):  # noqa: F811
    s = server()
    page = f"/api/v1/models/tenancy.environment/{s.env.pk}"

    def notice(who: Any = None) -> Any:
        return (who or s.person).get(page).json()["logs"].get("notice")

    ago(42)
    s.scan(B_SITE, **TWO)
    assert notice() is None  # a site that is still there is no matter of time
    ago(41)
    s.scan(unread=["/srv/b.conf"], **TWO)
    assert notice() is None  # nobody knows until when
    s.owners["b"] = s.env  # nothing else on the server is client B's
    ago(40)
    s.scan(**TWO)
    end = timezone.now() + timedelta(days=30)
    said = notice()
    assert f"{end.day} {end:%B %Y}" in said and "administrators" in said
    for name in ("b.test", "b.service", world.b.name, str(world.envs["B1-stg"])):
        assert name not in said
    assert notice(s.admin) is None
    ago(39)
    s.scan(s.other(), **TWO)
    assert notice() is None  # that one closes the log as well, for as long as it is there
    ago(38)
    s.scan(**TWO)
    ago(5)
    s.scan(**TWO)
    assert notice() is None and s.open()


@pytest.mark.parametrize("days", [None, 1, 40])
@pytest.mark.parametrize("whose", [A, OTHER["upstreams"]])
def test_many_sites_cost_no_more_queries_than_a_few(server, ago, days, whose):
    """Sites that are there (None), and those that were removed so many `days` ago."""
    s = server()
    gone = days or 1

    def queries(count: int, base: int) -> int:
        """That many sites come and go, up to `base` days ago."""
        many = [site(f"s{count}-{i}.test", upstreams=whose) for i in range(count)]
        for day, there in ((gone + 2, True), (gone + 1, True), (gone, not days), (0, not days)):
            ago(base + day)
            s.scan(*(many if there else []))
        s.write(line(timezone.now(), "now"))
        with CaptureQueriesContext(connection) as asked:
            s.read()
        return len(asked)

    few = queries(5, 50)
    assert queries(50, 0) <= few
    removed = Resource.objects.filter(kind="route", status__absent__isnull=False)
    assert removed.count() == (55 if days else 5)


# ----------------------------------------------------------------- the first scan of this version
def as_before(*, since: bool = True) -> None:
    """What an older SHISO had not written down: whose visitors a site has, and with `since` also
    where it led to and since when the log is known."""
    for route in Resource.objects.filter(kind="route"):
        for key in ("visitors", "behind") if since else ("visitors",):
            route.status.pop(key, None)
        route.save()
    for s in Scan.objects.all() if since else ():
        for probe in s.probes.values():
            probe.pop("known_since", None)
        s.save()


@pytest.mark.parametrize("since", [False, True])
@pytest.mark.parametrize("removed", [False, True])
def test_a_database_assigned_before_the_first_scan_shows_no_older_visitors(
    server, ago, since, removed
):
    s = server()
    b = B_SITE
    for day in (42, 10):
        ago(day)
        s.scan(b, **TWO)
    as_before(since=since)
    hand_over(s, s.env)
    for day in (9, 0):
        ago(day)
        s.scan(*([] if removed else [b]), **TWO)
    if removed:  # its address leads here for 21 days more, and nobody knows whose it was
        assert not s.open()
    else:
        assert s.days(25, 9.1, 8.9) == ["day 8.9"]


def test_a_site_that_was_gone_before_the_first_scan_counts_for_30_days(server, ago):
    s = server()
    ago(82)
    s.scan()
    s.adopt = False
    ago(81)
    s.scan(site("b.test", upstreams=OTHER["upstreams"]))
    ago(42)
    s.scan()
    Resource.objects.filter(kind="route", name="b.test").update(status={}, state="gone")
    as_before()
    for day, is_open in ((40, False), (11, False), (9, True)):
        ago(day)
        s.scan()
        assert s.open() is is_open, day


# --------------------------------------------------------------------- what closes nothing
OWN = [
    {"upstreams": A},
    {"redirects": ["a.test"]},
]


@pytest.mark.parametrize("block", OWN)
@pytest.mark.parametrize("adopt", [True, False])
def test_a_removed_site_of_client_a_closes_nothing(server, ago, block, adopt):
    s = server()
    ago(42)
    s.scan()
    s.adopt = adopt
    ago(41)
    s.scan(site("a2.test", **block))
    ago(40)
    s.scan()
    assert s.open()
    ago(0)
    s.scan()
    assert s.days(25, 1) == ["day 25", "day 1"]


@pytest.mark.parametrize("name", ["_", ""])
def test_a_removed_block_that_refused_every_request_had_no_visitors(server, ago, name):
    s = server()
    ago(41)
    s.scan(site(name, redirects=[]))
    assert s.open()
    ago(40)
    s.scan()
    assert s.open()
    ago(0)
    s.scan()
    assert s.days(25, 1) == ["day 25", "day 1"]


def test_a_proxy_without_a_site_any_more_does_not_close_the_log_of_another(server, ago):
    s = server()
    ago(3)
    s.scan(site("a.test", "caddy", upstreams=A))
    ago(2)
    s.scan()
    assert s.open()
    data = found(s.good)
    routes = data["discover.edge"]["routes"]["items"]
    routes[:] = [r for r in routes if r["kind"] != "caddy"]  # nothing is said about Caddy
    ago(1)
    scan(s.host, data)
    assert "caddy" not in sources.proxy_since(s.host.pk)
    assert s.open()


def test_the_visitors_of_a_removed_site_may_be_in_the_log_of_the_next_proxy(server, ago):
    """Client B's site was Nginx's, and Caddy has its ports now."""
    s = server("caddy")
    ago(41)
    s.scan(site("b.test", "nginx", **OTHER))
    ago(40)
    s.scan()
    assert not s.open()
    ago(0)
    s.scan()
    assert s.days(25, 9.9) == ["day 9.9"]


def test_a_removed_site_adds_nothing_to_the_inventory_of_a_scan(server, ago):
    """It is still one item, gone or waiting for the operator, as before."""
    s = server()
    ago(2)
    s.scan(s.other())
    ago(1)
    s.scan()
    gone = Resource.objects.get(kind="route", name="b.test")
    assert gone.state == "adopted" and gone.status["missing"]
    assert gone.proposals.filter(state="open").count() == 1
    ago(0)
    s.scan()
    assert gone.proposals.filter(state="open").count() == 1


def test_the_agent_helper_is_the_one_of_the_other_tests():
    assert issubclass(Server, Shop) and Agent().asked == []


def test_the_record_rules_have_one_condition_for_a_site_and_know_the_links_of_the_log_sources():
    folder = settings.BASE_DIR / "discovery" / "security"
    condition = (
        "'|', ('kind', '!=', 'route'), ('relations_out', 'any', [('kind', '=', 'routes_to'), "
        f"('basis', 'in', {list(visitors.ROUTE_BASES)}), ('target.relations_out', 'not any', "
        "[('target.environment_id', '!=', None), "
        "('target.environment_id', 'not in', environment_ids)]), "
        "('target.relations_out.target.place_name.resources', 'not any', "
        "[('environment_id', '!=', None), ('environment_id', 'not in', environment_ids)])])"
    )
    for name, times in (("resource", 1), ("candidate", 1), ("relation", 2)):
        text = (folder / f"discovery_{name}_security.xml").read_text("utf-8")
        assert text.count(condition) == text.count("'routes_to'") == times, name
