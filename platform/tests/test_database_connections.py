import socket
import threading

import pytest
from django.db import connection

from base import bus
from base.tests.left_open import left_open


@pytest.mark.django_db
def test_a_new_connection_reaches_the_database_while_a_test_answers_name_lookups(monkeypatch):
    elsewhere = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", 1))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [elsewhere])
    with bus.subscribe(["t.name"]):  # opens a connection of its own, as the growing pool does
        pass


def _query() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")


@pytest.mark.django_db
def test_a_thread_that_ends_with_a_connection_is_named_once_and_the_connection_goes_back():
    thread = threading.Thread(target=_query, name="forgot")
    thread.start()
    thread.join()
    (told,) = left_open()
    assert "'forgot'" in told and "test_a_thread_that_ends" in told
    assert left_open() == []


@pytest.mark.django_db
def test_a_thread_that_closes_is_not_named():
    def closes() -> None:
        _query()
        connection.close()

    thread = threading.Thread(target=closes)
    thread.start()
    thread.join()
    assert left_open() == []
