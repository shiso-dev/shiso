"""The e2e `page` fixture waits for live-server requests to end before the database flush."""

import threading
import time

import pytest

from .test_web_e2e import RequestsInFlight


def test_idle_waits_for_a_running_request_and_fails_loudly_for_one_that_never_ends():
    with RequestsInFlight() as flight:
        flight._started()
        threading.Timer(0.3, flight._finished).start()
        began = time.monotonic()
        flight.wait_idle(timeout=5)
        assert time.monotonic() - began >= 0.25
        flight._started()
        with pytest.raises(AssertionError, match="still being handled"):
            flight.wait_idle(timeout=0.3)
        flight._finished()
