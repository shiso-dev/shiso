"""From when on a person who is not an administrator reads the web proxy's log: since everything in
the proxy is known. What was written before may be anybody's, so no answer has a line of it."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as
from discovery.models import Resource, Scan
from fleet.tests.agents_helpers import make_agent, make_operation
from monitoring.logs import sources, transport
from monitoring.tests.test_logs import PATHS, log_read, people  # noqa: F401
from monitoring.tests.test_proxy_users import A, container, found, labels, odoo, scan, site

pytestmark = pytest.mark.django_db
KINDS = ["nginx", "caddy", "traefik"]
KEY = {"nginx": "proxy_access", "caddy": "proxy", "traefik": "proxy"}
OTHER = {"upstreams": ["10.0.0.9:80"]}  # a site of somebody else, on another server


def ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def line(at: datetime | None, text: str) -> dict[str, Any]:
    return {"severity": "info", "text": text} | ({"at": ms(at)} if at else {})


class Agent:
    """Answers with these lines whatever it is asked, as an agent that knows of no such limit."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = {}

    def read(self, _agent: Any, request: dict[str, Any], by: int | None = None) -> dict[str, Any]:
        self.asked.append(request)
        return {"reply": self.reply}


class Shop:
    """The server of client A, and what its developer gets of the proxy's log."""

    def __init__(self, env: Any, person: Any, admin: Any, kind: str, agent: Agent) -> None:
        self.env, self.kind, self.agent = env, kind, agent
        self.person, self.admin = api_as(person), api_as(admin)
        self.machine = make_agent()[0]
        self.host = self.machine.host
        traefik = kind == "traefik"
        self.good = labels("a.test", "a") if traefik else site(kind=kind, upstreams=A)
        self.more: dict[str, Any] = (
            {"odoos": (), "containers": (container("a"),)} if traefik else {}
        )

    def scan(self, *others: dict[str, Any], **more: Any) -> datetime:
        """Returns the time right before it."""
        before = timezone.now()
        scan(self.host, found(self.good, *others, **{**self.more, **more}))
        Resource.objects.exclude(state="gone").update(state="adopted")
        Resource.objects.filter(kind="database").update(environment=self.env)
        return before

    def other(self, name: str = "b.test", **block: Any) -> dict[str, Any]:
        if self.kind == "traefik":
            return labels(name, "b", "wordpress")
        return site(name, self.kind, **(block or OTHER))

    def read(self, who: Any = None, route: str = "/logs/", **q: Any) -> Any:
        q = {
            "source": KEY[self.kind],
            **({"at": ms(timezone.now())} if "text" in route else {}),
            **q,
        }
        return (who or self.person).post(*log_read(route, self.env, **q), format="json")

    def texts(self, **q: Any) -> list[str]:
        r = self.read(**q)
        assert r.status_code == 200, r.content
        return [x["text"] for x in r.json()["lines"]]

    def write(self, *lines: dict[str, Any], **reply: Any) -> None:
        self.agent.reply = {"lines": list(lines), "cursor": "c", **reply}


@pytest.fixture
def agent():
    agent = Agent()
    old = transport.use(agent)
    yield agent
    transport.use(old)


@pytest.fixture
def shop(world, people, agent):  # noqa: F811
    def make(kind: str = "nginx") -> Shop:
        return Shop(world.envs["A1-stg"], people["a"], people["admin"], kind, agent)

    return make


def around(shop: Shop, before: datetime) -> None:
    """The log: a line of just before the last scan, one without a time, one written now."""
    shop.write(
        line(before - timedelta(days=30), "month"),
        line(before, "before"),
        line(None, "no time"),
        line(timezone.now() + timedelta(seconds=1), "now"),
    )


# ------------------------------------------------------------------ when everything became known
@pytest.mark.parametrize("kind", KINDS)
def test_the_lines_from_before_a_site_left_stay_with_administrators(shop, kind):
    s = shop(kind)
    s.scan(s.other())
    assert s.read().status_code == 404
    around(s, s.scan())
    assert s.read().status_code == 404  # for 30 days more: test_sites_gone
    assert len(s.read(s.admin).json()["lines"]) == 4


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "missed", [{"unread": ["/srv/b.conf"]}, {"truncated": True}, {"status": "error"}]
)
def test_the_lines_of_a_time_when_something_was_not_read_stay_too(shop, kind, missed):
    s = shop(kind)
    s.scan()
    s.scan(**missed)
    assert s.read().status_code == 404
    around(s, s.scan())
    assert s.texts() == ["now"]


@pytest.mark.parametrize("kind", KINDS)
def test_the_log_of_a_new_server_may_be_older_than_its_first_scan(shop, kind):
    s = shop(kind)
    around(s, s.scan())
    assert s.texts() == ["now"]


def test_a_failed_scan_and_a_long_gap_begin_a_new_time(shop):
    s = shop()
    first = s.scan()
    second = s.scan()
    around(s, second)
    assert s.texts() == ["before", "now"]  # known since the first one: the control
    now = timezone.now()
    Scan.objects.create(operation=make_operation(), host=s.host, state="failed", finished_at=now)
    around(s, s.scan())
    assert s.texts() == ["now"]
    Scan.objects.update(finished_at=timezone.now() - timedelta(minutes=46))
    around(s, s.scan())
    assert s.texts() == ["now"]
    Scan.objects.update(finished_at=timezone.now() - timedelta(minutes=44))
    around(s, s.scan())
    assert s.texts() == ["before", "now"]
    assert first < second


def test_a_scan_that_is_still_running_changes_nothing(shop):
    s = shop()
    s.scan()
    Scan.objects.create(operation=make_operation(), host=s.host)
    around(s, s.scan())
    assert s.texts() == ["before", "now"]


def test_a_scan_of_an_older_version_does_not_say_since_when(shop):
    s = shop()
    s.scan()
    last = Scan.objects.latest("pk")
    last.probes["edge.nginx"].pop("known_since", None)
    last.save()
    assert s.read().status_code == 404
    around(s, s.scan())
    assert s.texts() == ["now"]


B = ["127.0.0.1:9069"]
B_TOO = {"odoos": (odoo("a", http_port="8069"), odoo("b", http_port="9069"))}


@pytest.mark.parametrize("kind", ["nginx", "caddy"])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (OTHER, {"redirects": ["a.test"]}),
        ({}, {"upstreams": A}),
        ({"upstreams": B}, {"upstreams": A}),
        ({"upstreams": B}, None),
    ],
)
def test_a_site_that_changes_hands_begins_a_new_time(shop, kind, before, after):
    s = shop(kind)

    def sites(block: dict[str, Any] | None) -> list[dict[str, Any]]:
        return [] if block is None else [site("b.test", kind, **block)]

    s.scan(*sites(before), **B_TOO)
    around(s, s.scan(*sites(after), **B_TOO))
    assert s.texts() == ["now"]
    around(s, s.scan(*sites(after), **B_TOO))
    assert s.texts() == ["before", "now"]  # the next scan begins none


def test_each_proxy_has_its_own_time(shop):
    s = shop()
    two = site("a.test", "caddy", upstreams=A)
    s.scan(two, site("b.test", "caddy", upstreams=B), **B_TOO)
    around(s, s.scan(two, **B_TOO))
    assert s.texts() == ["before", "now"]
    assert s.texts(source="proxy") == ["now"]


def test_what_brings_nobody_elses_lines_along_begins_no_time(shop):
    s = shop()
    refusing = site("_", redirects=[])
    s.scan(refusing)
    around(s, s.scan(refusing, site("new.test", upstreams=A)))
    assert s.texts() == ["before", "now"]


def test_a_server_whose_clock_is_ahead_writes_later_times(shop):
    s = shop()
    s.machine.clock_skew_ms = -90_000  # the platform's clock minus the server's
    s.machine.save()
    s.scan()
    now = timezone.now()
    s.write(line(now + timedelta(seconds=80), "before"), line(now + timedelta(seconds=99), "now"))
    assert s.texts() == ["now"]


# ----------------------------------------------------------------------------- every way to read
@pytest.mark.parametrize("route", list(PATHS))
def test_no_route_gives_an_older_line(shop, route):
    s = shop()
    around(s, s.scan())
    body = s.read(route=route).content.decode()
    assert "now" in body
    assert not [x for x in ("month", "before", "no time") if x in body]
    assert "before" in s.read(s.admin, route).content.decode()


def test_a_live_tail_gives_no_older_line(shop):
    s = shop()
    around(s, s.scan())
    cursor = s.read().json()["cursor"]
    assert s.texts(cursor=cursor) == ["now"]
    assert s.agent.asked[-1]["cursor"] == "c"


@pytest.mark.parametrize("asked", [{}, {"since": 5}, {"since": 5, "until": 9}, {"until": 9}])
def test_the_agent_is_not_asked_for_older_lines(shop, asked):
    """Otherwise what it says about lines nobody shows (more match, how old) would tell of them."""
    s = shop()
    before = int(s.scan().timestamp())
    around(s, timezone.now())
    assert s.texts(**asked) in (["now"], ["before", "now"])
    sent = s.agent.asked[-1]
    until = sent.get("until", int(timezone.now().timestamp()))
    assert before <= sent["since"] <= until or sent["since"] == until == 9
    assert until - sent["since"] <= 24 * 3600


def test_a_long_known_log_is_still_read_one_day_at_a_time(shop):
    s = shop()
    s.scan()
    last = Scan.objects.latest("pk")
    long_ago = timezone.now() - timedelta(days=9)
    last.probes["edge.nginx"]["known_since"] = long_ago.isoformat()
    last.save()
    around(s, timezone.now())
    s.texts()
    day = int((timezone.now() - timedelta(days=1)).timestamp())
    assert day - 5 <= s.agent.asked[-1]["since"] <= day + 5
    asked = int(timezone.now().timestamp()) - 500
    s.texts(since=asked)
    assert s.agent.asked[-1]["since"] == asked


def test_nginx_error_lines_have_no_zone_and_count_a_day_later(shop):
    """14 hours ahead of UTC is the most there is."""
    s = shop()
    s.scan()
    now = timezone.now()
    s.write(
        line(now + timedelta(hours=14), "2026/12/22 10:00:00 [error] maybe earlier"),
        line(now + timedelta(hours=24, seconds=1), "2026/12/22 10:00:00 [error] later"),
    )
    assert s.texts(source="proxy_error") == ["2026/12/22 10:00:00 [error] later"]


@pytest.mark.parametrize("source", ["proxy_error", "proxy_access"])
def test_a_time_that_has_only_begun_is_a_range_for_a_server_whose_clock_is_behind(shop, source):
    """The agent refuses a range that ends before it begins, and without an end it takes its own
    clock's."""
    s = shop()
    s.scan()
    s.write()
    assert s.texts(source=source) == []
    sent = s.agent.asked[-1]
    assert sent["since"] <= int(timezone.now().timestamp()) < sent["until"]


def test_a_time_without_a_zone_in_another_proxy_log_is_no_time(shop):
    s = shop("caddy")
    s.scan()
    soon = timezone.now() + timedelta(seconds=1)
    zoned = ["2026-12-22T10:00:00Z a", "2026-12-22T10:00:00.123+05:00 b", '{"ts":1.5} c']
    s.write(
        *(line(soon, t) for t in ("2026/12/22 10:00:00.123\tINFO x", "2026-12-22T10:00:00 y")),
        *(line(soon, t) for t in zoned),
    )
    assert s.texts() == zoned


def test_access_withdrawn_while_the_agent_answers_counts_for_the_lines(shop):
    """A scan that ends meanwhile may begin a new time: the answer is judged by the newest one."""
    s = shop()
    s.scan(site("b.test", upstreams=A))
    s.scan(site("b.test", upstreams=A))
    old = s.agent.read

    def read(*asked: Any, **by: Any) -> Any:
        around(s, s.scan())  # b.test went away
        return old(*asked, **by)

    s.agent.read = read
    assert s.texts() == ["now"]


# ------------------------------------------------------------------------------- what is said
def test_the_answer_says_since_when_when_there_is_an_earlier_part(shop):
    s = shop()
    start = s.scan()

    def at(**q: Any) -> Any:
        return s.read(**q).json().get("shown_since")

    around(s, start)
    shown = at()
    assert ms(start) <= shown <= ms(timezone.now())
    assert at(source="proxy_error") == shown + 24 * 3600 * 1000
    assert at(since=int(timezone.now().timestamp()) + 60) is None  # asked for later lines only
    assert "shown_since" not in s.read(s.admin).json()
    recent, early = int(timezone.now().timestamp()) + 5, int(start.timestamp()) - 50
    s.write(oldest=recent, at_start=True)
    assert at() is None  # the log begins later
    s.write(at_start=True)
    assert at() is None  # it is empty
    s.write(oldest=early, at_start=True, truncated=True)
    said = s.read().json()
    assert said["shown_since"] == shown
    assert "oldest" not in said and "at_start" not in said
    assert s.read(s.admin).json()["oldest"] == early


def test_a_line_that_is_left_out_is_not_counted_as_more(shop):
    s = shop()
    around(s, s.scan())
    s.agent.reply["truncated"] = True
    assert not s.read().json().get("truncated")
    s.write(line(timezone.now() + timedelta(seconds=1), "now"), truncated=True)
    assert s.read().json()["truncated"]


def test_the_known_time_is_kept_for_each_proxy(shop):
    s = shop()
    before = s.scan()
    since = sources.proxy_since(s.host.pk)
    assert set(since) == set(KINDS)
    assert all(ms(before) <= at <= ms(timezone.now()) for at in since.values())
    s.scan()
    assert sources.proxy_since(s.host.pk) == since
