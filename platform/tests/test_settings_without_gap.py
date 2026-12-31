"""A live server still answers a closed page's request while the test puts its settings back."""

import threading

from django.conf import settings
from django.test import override_settings


def test_a_request_never_meets_empty_settings_while_a_test_changes_them():
    done = threading.Event()
    failures: list[Exception] = []

    def read() -> None:
        while not done.is_set():
            try:
                assert settings.SHISO_GAP in (1, 2)  # type: ignore[misc]
            except Exception as exc:
                failures.append(exc)
                return

    with override_settings(SHISO_GAP=1):
        reader = threading.Thread(target=read)
        reader.start()
        for _ in range(20_000):
            with override_settings(SHISO_GAP=2):
                pass
        done.set()
        reader.join()
        assert settings.SHISO_GAP == 1  # type: ignore[misc]
    assert not failures, failures[0]
    assert not hasattr(settings, "SHISO_GAP")
