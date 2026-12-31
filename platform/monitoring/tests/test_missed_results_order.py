"""Results that the alert log did not take over are told again, the newest first."""

from datetime import timedelta

import pytest

from base.mail_server import queue
from monitoring import delivery, dispatch
from monitoring.tests.channel_helpers import closed_port, model
from monitoring.tests.test_alert_mail import admin as admin
from monitoring.tests.test_alert_mail import email_rows, mail_server, server_incident
from tests.growth_registration import outgoing_mail

pytestmark = pytest.mark.django_db


def test_missed_results_are_told_newest_first(admin, monkeypatch):
    mail_server(closed_port())
    incident = server_incident()
    for kind in ("opened", "reminder", "recovered"):
        dispatch.dispatch(incident, kind)
    rows = list(email_rows().order_by("pk"))
    mails = [outgoing_mail(timedelta(minutes=1)).get() for _ in rows]
    for row, mail in zip(rows, mails, strict=True):
        model("Delivery").objects.filter(pk=row.pk).update(mail=mail)
    told: list[int] = []
    monkeypatch.setattr(queue, "tell", lambda mail: told.append(mail.pk))
    delivery.send_due()
    assert len(rows) == 3 and told == [mail.pk for mail in reversed(mails)]
