"""M06-5 (f) and (g), decision 0158: one channel contract per kind; a message is a fixed small
structure; a new kind needs no change to core."""

import dataclasses

import pytest

from monitoring.tests.channel_helpers import MESSAGE_FIELDS, make_message, message_fields, mod

pytestmark = pytest.mark.django_db


def test_a_message_holds_exactly_the_fixed_fields():  # (g)
    assert message_fields() == MESSAGE_FIELDS


def test_a_message_cannot_carry_a_log_line_or_a_secret():  # (g)
    for extra in ("log", "log_lines", "body", "password", "secret"):
        with pytest.raises(TypeError):
            make_message(**{extra: "x"})
    assert dataclasses.fields(mod("channels.contract").Message)  # a dataclass, not a free dict
    with pytest.raises(dataclasses.FrozenInstanceError):
        make_message().severity = "info"


def test_every_registered_kind_declares_a_key_a_contract_version_and_a_send():
    kinds = mod("channels.contract").kinds()
    assert {"in_app", "email", "webhook"} <= set(kinds)
    for key, kind in kinds.items():
        assert kind.key == key
        assert isinstance(kind.contract, int) and kind.contract >= 1
        assert callable(kind.send)


def test_a_kind_with_a_newer_contract_than_core_supports_is_refused_at_load():
    contract = mod("channels.contract")

    class FromTheFuture(contract.ChannelKind):  # type: ignore[misc,name-defined]
        key = "from_the_future"
        fields = ()
        contract = 999

        def send(self, message, channel, recipient):
            raise AssertionError

    with pytest.raises(Exception, match="contract"):
        contract.register(FromTheFuture)
    assert "from_the_future" not in contract.kinds()


def test_the_in_app_kind_is_registered_and_needs_no_settings():
    kind = mod("channels.contract").kinds()["in_app"]
    assert tuple(kind.fields) == ()
    assert mod("models").Channel.objects.filter(kind="in_app", active=True).count() == 1
