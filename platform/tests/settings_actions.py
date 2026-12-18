"""The real settings plus the test-only actions, for a subprocess that must run as the web user."""

from shiso.settings import *  # noqa: F403

SHISO_TEST_ACTIONS = True
