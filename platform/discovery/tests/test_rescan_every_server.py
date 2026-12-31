"""Every server with something adopted is scanned within every re-scan interval, whatever its id and
the interval. The tests play the job's real start times: once a minute, on the minute or a little
late, so the last run of an interval comes about a minute before its end."""

from datetime import UTC, datetime, timedelta

import pytest

from base.configuration import values
from base.configuration.models import Setting
from base.tracking import track
from discovery import rescan
from discovery.models import Scan
from discovery.retention import rescans
from discovery.tests.test_prune_rescans import resource
from fleet.tests.agents_helpers import make_agent, make_host, make_operation

pytestmark = pytest.mark.django_db

INTERVALS = [1, 2, 5, 15, 60]  # minutes
IDS = range(1, 1001)
START = int(datetime(2026, 12, 23, tzinfo=UTC).timestamp())  # each interval starts here


def every(minutes: int) -> None:
    Setting.objects.filter(key="discovery.rescan_interval_minutes").update(value=str(minutes))
    values.forget()


def adopted_host(pk: int) -> None:
    host = make_host(enrolled=True, pk=pk)
    make_agent(host=host)
    scan = Scan.objects.create(operation=make_operation(), host=host, state="succeeded")
    found = resource(host, first=scan, last=scan)
    found.state = "adopted"
    found.save()
    track(found, None)


def rule() -> tuple[int, dict[int, int]]:
    """The interval and each server's offset, read once for a whole case."""
    return rescan.slot_seconds(), {h: rescan.offset(h) for h in IDS}


def scans(slot_seconds: int, offset: int, runs: list[int]) -> list[int]:
    """The runs that scan a server, by the rule of `start_rescans`: once per interval, as soon
    as its offset has passed."""
    done: set[int] = set()
    found = []
    for at in runs:
        slot, into = divmod(at, slot_seconds)
        if offset <= into and slot not in done:
            done.add(slot)
            found.append(at)
    return found


@pytest.mark.parametrize("late", [0, 1, 50])
@pytest.mark.parametrize("minutes", INTERVALS)
def test_every_server_is_scanned_once_in_every_interval(minutes, late):
    every(minutes)
    runs = [START + m * 60 + late for m in range(3 * minutes)]
    slot, offsets = rule()
    never = {h: n for h in IDS if (n := len(scans(slot, offsets[h], runs))) != 3}
    assert never == {}, f"{len(never)} of {len(IDS)} servers"


@pytest.mark.parametrize("late", [0, 50])
@pytest.mark.parametrize("minutes", INTERVALS)
def test_a_run_left_out_delays_a_server_and_never_drops_it(minutes, late):
    every(minutes)
    slot, offsets = rule()
    for left_out in range(minutes, 2 * minutes):  # each run of the middle interval in turn
        runs = [START + m * 60 + late for m in range(3 * minutes) if m != left_out]
        if minutes == 1:  # the only run of its interval: the next one scans, a minute later
            assert all(scans(slot, offsets[h], runs) == runs for h in IDS)
            continue
        assert [h for h in IDS if len(scans(slot, offsets[h], runs)) != 3] == [], left_out


@pytest.mark.parametrize("minutes", [5, 15, 60])
def test_the_servers_stay_spread_over_the_interval(minutes):
    every(minutes)
    per_minute = [0] * minutes
    for host_id in IDS:
        per_minute[rescan.offset(host_id) // 60] += 1
    used = [n for n in per_minute if n]
    assert len(used) >= minutes - 2 and max(used) <= 1.5 * len(IDS) / len(used), per_minute


@pytest.mark.parametrize("minutes", INTERVALS)
def test_the_job_itself_scans_the_last_server_of_the_interval(minutes):
    every(minutes)
    pk = max(IDS, key=rescan.offset)
    first = START - START % rescan.slot_seconds()
    adopted_host(pk)
    started = []
    for m in range(2 * minutes):
        at = datetime.fromtimestamp(first, UTC) + timedelta(minutes=m)
        started.append(rescan.start_rescans(at=at))
        rescans().filter(state="queued").update(state="running")  # its worker begins it
    assert (sum(started[:minutes]), sum(started[minutes:])) == (1, 1), started
