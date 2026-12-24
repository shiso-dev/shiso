""" "Unchangeable" does not stay for ever on a storage that SHISO can no longer look at."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import InvalidToken
from django.utils import timezone

from base.backup_storage import rclone, services
from base.backup_storage.models import Destination
from base.configuration.models import Setting
from base.configuration.values import settings_value
from base.modules.changes import module_changes
from base.tests.backup_storage_helpers import NAME, names, storage  # noqa: F401
from base.tests.test_backup_storage_protection import main, tested  # noqa: F401

pytestmark = pytest.mark.django_db
SETTING = "base.unchangeable_unseen_days"


def proven(main: Any, storage: Any, days: int) -> Any:  # noqa: F811
    storage.lock()
    tested(main)
    seen = timezone.now() - timedelta(days=days)
    Destination.objects.filter(pk=main.pk).update(protection_seen_at=seen)
    return seen


def test_seven_days_and_no_level() -> None:
    assert settings_value(SETTING) == 7
    assert Setting.objects.get(key=SETTING).levels == []


@pytest.mark.parametrize(("days", "kept"), [(6, True), (8, False)])
def test_a_refused_login_keeps_the_word_for_so_long(
    main: Any,  # noqa: F811
    storage: Any,  # noqa: F811
    days: int,
    kept: bool,
) -> None:
    seen = proven(main, storage, days)
    storage.refuses = "InvalidAccessKeyId"
    assert services.look_again() == (0, 0 if kept else 1, 1)
    main.refresh_from_db()
    assert main.protection == ("unchangeable" if kept else "changeable")
    assert services.usable_by(None).exists() is kept
    assert main.protection_seen_at == seen  # a failed look is no look
    if not kept:
        assert "7 days" in main.protection_reason
        assert rclone.SENTENCES["InvalidAccessKeyId"] in main.protection_reason


def test_the_number_of_days_is_the_setting(main: Any, storage: Any) -> None:  # noqa: F811
    proven(main, storage, 8)
    setting = Setting.objects.get(key=SETTING)
    setting.value = "10"
    setting.save()
    storage.refuses = "InvalidAccessKeyId"
    assert services.look_again() == (0, 0, 1)


def test_a_good_look_begins_the_days_anew(main: Any, storage: Any) -> None:  # noqa: F811
    proven(main, storage, 8)
    assert services.look_again() == (1, 0, 0)
    storage.refuses = "InvalidAccessKeyId"
    assert services.look_again() == (0, 0, 1)


def test_a_login_that_cannot_be_read_ends_it_too(
    main: Any,  # noqa: F811
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    proven(main, storage, 8)
    other = Destination.objects.create(
        name="Other", kind="s3", endpoint=f"https://{NAME}", bucket="backups",
        protection="unchangeable", protection_seen_at=timezone.now(),
    )  # fmt: skip
    real = Destination.read_secret

    def read(self: Destination) -> str:
        if self.pk == main.pk:
            raise InvalidToken
        return real(self)

    monkeypatch.setattr(Destination, "read_secret", read)
    assert services.look_again() == (1, 1, 1)
    main.refresh_from_db()
    other.refresh_from_db()
    assert (main.protection, other.protection) == ("changeable", "unchangeable")


@pytest.mark.parametrize(("days", "offered"), [(6, True), (8, False)])
def test_an_old_proof_is_not_offered_although_nothing_has_looked(
    main: Any,  # noqa: F811
    storage: Any,  # noqa: F811
    days: int,
    offered: bool,
) -> None:
    proven(main, storage, days)
    main.refresh_from_db()
    assert services.usable_by(None).exists() is offered
    assert services.unused_because(main) == ("" if offered else services.UNSEEN.format(days=7))


def test_the_number_of_days_protects_shiso(tmp_path: Path) -> None:
    assert Setting.objects.get(key=SETTING).sensitive
    values = {"key": SETTING, "type": "int", "help": "Days.", "levels": ["client"], "section": "a"}
    assert SETTING in (Setting.levels_error(values) or "")
    (tmp_path / "data.xml").write_text(
        f"""<odoo><record id="days" model="configuration.Setting">
        <field name="key">{SETTING}</field><field name="type">int</field>
        <field name="help">Days.</field><field name="default">3650</field></record></odoo>""",
        encoding="utf-8",
    )
    manifest = {"name": "example", "depends": ["base"], "data": ["data.xml"]}
    module = SimpleNamespace(name="example", path=tmp_path, manifest=manifest, apps=())
    assert [(c.target, c.security) for c in module_changes(module)] == [(SETTING, True)]
