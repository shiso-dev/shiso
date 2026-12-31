"""The echo and noop test actions exist only under test settings (audit FL-16)."""

from fleet.operations.actions import ACTIONS

TEST_ACTIONS = ("noop.echo", "agent.noop_marker")


def test_the_production_registry_has_no_test_action(run_python):
    done = run_python(
        "import django; django.setup()\n"
        "from fleet.operations.actions import ACTIONS, action_choices\n"
        "print(sorted(ACTIONS)); print(action_choices())"
    )
    assert done.returncode == 0, done.stderr
    for key in TEST_ACTIONS:
        assert key not in done.stdout, key
    # "Test from the server" of a backup destination is a real operation, not a test action.
    real = (
        done.stdout.lower().replace("backup.destination.test", "").replace("destination test", "")
    )
    assert "test" not in real


def test_the_test_actions_are_registered_under_test_settings():
    for key in TEST_ACTIONS:
        assert key in ACTIONS
