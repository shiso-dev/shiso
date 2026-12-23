"""The core kind that needs no settings: the incident already shows in the Incidents page and the
attention count, so there is nothing more to send (open owner question 2 of M06-5)."""

from typing import TYPE_CHECKING, Any

from monitoring.channels.contract import ChannelKind, Message, SendResult

if TYPE_CHECKING:
    from monitoring.models import Channel


class InAppKind(ChannelKind):
    key = "in_app"
    label = "In app"
    contract = 1

    def send(self, message: Message, channel: "Channel", recipient: Any) -> SendResult:
        return SendResult(ok=True)
