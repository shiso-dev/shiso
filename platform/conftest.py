import os
import subprocess
import sys
from collections.abc import Callable, Iterator

import pytest
from django.conf import LazySettings, settings

from base.tests.environment import FAKE_ENV, PLATFORM_DIR
from base.tests.left_open import left_open

# Each test run polls its own Temporal task queue, named after its database and xdist worker, or
# a Temporal worker of another run (another xdist worker, or another checkout sharing the dev
# Temporal server) could take its tasks. Set here, before any test imports the dispatcher, and
# inherited by the worker and dispatcher subprocesses.
os.environ["SHISO_TASK_QUEUE"] = "-".join(
    filter(
        None,
        [
            "shiso-operations-v1",
            os.environ.get("SHISO_DB_NAME"),
            os.environ.get("PYTEST_XDIST_WORKER"),
        ],
    )
)
# pytest-django has loaded the settings before this file runs, so the test process needs the
# queue in the setting too (the dispatcher reads the setting, not the environment).
settings.SHISO_TASK_QUEUE = os.environ["SHISO_TASK_QUEUE"]


def _set_without_gap(self: LazySettings, name: str, value: object) -> None:
    """`override_settings` replaces `_wrapped`. Django empties the object first and then sets it,
    and a request that a live server still answers meets None in between. Here the new one is first.
    """
    if name == "_wrapped":
        self.__dict__[name] = value
        for cached in list(self.__dict__):
            if cached != name:
                self.__dict__.pop(cached, None)
    else:
        _set(self, name, value)


_set = LazySettings.__setattr__
LazySettings.__setattr__ = _set_without_gap  # type: ignore[method-assign, assignment]


@pytest.fixture
def run_python() -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run code in a fresh interpreter with a scrubbed environment (only PATH + FAKE_ENV)."""

    def run(
        code: str = "",
        *,
        argv: list[str] | None = None,
        drop: tuple[str, ...] = (),
        **overrides: str,
    ) -> subprocess.CompletedProcess[str]:
        env = {"PATH": os.environ["PATH"], "DJANGO_SETTINGS_MODULE": "shiso.settings"}
        env |= {k: v for k, v in FAKE_ENV.items() if k not in drop} | overrides
        return subprocess.run(
            argv or [sys.executable, "-c", code],
            cwd=PLATFORM_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    return run


@pytest.fixture(autouse=True)
def _browser_orm(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("e2e"):
        # Playwright's sync runner owns an event loop on the test thread.
        monkeypatch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "true")


@pytest.fixture(autouse=True)
def _clear_cache(request: pytest.FixtureRequest) -> None:
    """allauth keeps TOTP replay protection and rate limits in the cache; isolate tests.

    The cache is database-backed, so only tests that may use the database can clear it.
    """
    if request.node.get_closest_marker("django_db") or {"db", "transactional_db"} & set(
        request.fixturenames
    ):
        from django.core.cache import caches

        caches["default"].clear()

        from base.configuration import values
        from base.configuration.models import Setting
        from base.configuration.values import forget, settings_value

        values.TTL = float("inf")  # a test that outlives the 10 s cache must not re-read mid-count
        forget()  # a rolled-back test fires no save signal; keep its settings out of the next
        if Setting.objects.exists():  # warm: a query-counting test must not count the first read
            settings_value("base.list_page_size")


@pytest.fixture(autouse=True)
def _no_real_password_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test never asks the public service for leaked passwords: a stand-in answers "not listed".
    The tests of the lookup itself play the service (`base/tests/test_password_checks.py`)."""
    from base.accounts import password_checks

    monkeypatch.setattr(password_checks, "ask", lambda prefix: f"{'0' * 35}:1")


_exit_status = 0


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    global _exit_status
    _exit_status = int(exitstatus)


def pytest_unconfigure(config: pytest.Config) -> None:
    # temporalio's native runtime can SIGSEGV during interpreter shutdown, which would turn a green
    # run red (docs/evidence/readiness-sigsegv.md); skip finalisation once the results are out.
    if "temporalio" in sys.modules:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_exit_status)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> object:
    """A transactional test flushes the whole database, including the roles the migrations
    seeded, which later tests expect. After its fixtures are gone, put them back with the seed
    migration's own function. The flush also passes over the tables that Django does not manage (the
    measurements): their rows would meet whichever test comes next in this worker. This replaces the
    old workaround of naming such modules test_zz_* so that they sorted last (A5 and A7
    carry-forward, closed by the M04 gate).

    It also fails the test after which a thread has ended without closing its database
    connection."""
    try:
        return (yield)
    finally:
        left = left_open()
        marker = item.get_closest_marker("django_db")
        # After the last test the test database is already gone; no later test needs the roles.
        transactional = (
            marker is not None and marker.kwargs.get("transaction")
        ) or "transactional_db" in getattr(item, "fixturenames", ())
        # A skipped test has no fixtures: it flushed nothing and may have no test database yet.
        if transactional and nextitem is not None and getattr(item, "funcargs", None):
            from django.apps import apps
            from django.db import connection
            from pytest_django.plugin import blocking_manager_key

            from base.tests.m02_world import ensure_roles

            unmanaged = [m._meta.db_table for m in apps.get_models() if not m._meta.managed]
            with item.config.stash[blocking_manager_key].unblock():
                if unmanaged:
                    with connection.cursor() as cursor:
                        cursor.execute(f"TRUNCATE {', '.join(unmanaged)}")
                ensure_roles()
        if left:
            pytest.fail(f"database connection never closed: {'; '.join(left)}", pytrace=False)


def pytest_configure(config: pytest.Config) -> None:
    from tests import quarantine

    config.pluginmanager.register(quarantine, "shiso-quarantine")
    if os.environ.get("SHISO_TRACE_DIR"):
        from tests.tracing import Tracer  # opt-in: CI sets it and uploads the folder on failure

        config.pluginmanager.register(Tracer(os.environ["SHISO_TRACE_DIR"]), "shiso-trace")
    if os.environ.get("SHISO_SHARD"):
        from tests.shard import Shard  # opt-in: CI's test matrix sets it

        config.pluginmanager.register(Shard(os.environ["SHISO_SHARD"]), "shiso-shard")
    if os.environ.get("SHISO_TEST_MAP"):
        from tests.testmap import Recorder  # opt-in: scripts/pick-tests.py reads what it records

        config.pluginmanager.register(Recorder(), "shiso-test-map")


def _mail_is_loaded() -> bool:
    """False when only `base` is loaded (`tests.base_only_settings`): the folder is there, but
    importing its models would fail."""
    return any(module.name == "mail" for module in settings.SHISO_MODULES)


@pytest.fixture(autouse=True)
def _no_unclaimed_tracked_change() -> Iterator[None]:
    """A create or a tracked change that no write path claimed with `track(instance, actor)`
    would be written by the system actor at commit with a `mail.no_actor` warning; here it fails the
    test, so every write path the suite covers is proven to name its person. A create made by test
    code itself is set-up, not a write path, and passes."""
    yield
    if not _mail_is_loaded():
        return
    from mail.thread import unclaimed

    left = [str(o) for o in unclaimed() if not (o.adding and "/tests/" in o.where)]
    assert not left, f"changes nobody claimed (mail.no_actor): {left}"


def pytest_collection_finish(session: pytest.Session) -> None:
    """The tables of the chatter and of backups go into the lists of the locked growth test (see
    `tests/ch1_growth.py` and `tests/backup_growth.py`)."""
    if not _mail_is_loaded():
        return
    from tests import backup_growth, ch1_growth

    ch1_growth.register()
    backup_growth.register()
