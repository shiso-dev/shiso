"""A person's own choice of how to be told (`PersonSettings`), read and saved by Preferences."""

from typing import Any, cast

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.models import User
from base.mail_server.services import first_active
from mail.models import Channel, PersonSettings

NO_ADDRESS = (
    "Your account has no email address, so SHISO cannot email you. Ask an administrator to add one."
)
ADDRESS = "Emails go to {}."


class NotificationChoiceSerializer(serializers.Serializer[Any]):
    notification = serializers.ChoiceField(choices=Channel.values)
    has_email = serializers.BooleanField(read_only=True)
    can_send = serializers.BooleanField(read_only=True)
    note = serializers.CharField(read_only=True)  # said under the choices

    def validate_notification(self, chosen: str) -> str:
        if chosen == Channel.EMAIL and not self.context["request"].user.email:
            raise serializers.ValidationError(NO_ADDRESS)
        return chosen


class NotificationPreferenceView(APIView):
    @extend_schema(responses=NotificationChoiceSerializer)
    def get(self, request: Request) -> Response:
        person = cast(User, request.user)
        row = PersonSettings.objects.filter(person=person).first()
        data = {
            # the choice in effect (`routing.notify`); a stored one returns with a new address
            "notification": row.notification if row and person.email else Channel.BELL,
            "has_email": bool(person.email),
            "can_send": first_active() is not None,
            "note": ADDRESS.format(person.email) if person.email else NO_ADDRESS,
        }
        return Response(data, headers={"Cache-Control": "no-store"})

    @extend_schema(request=NotificationChoiceSerializer, responses=NotificationChoiceSerializer)
    def patch(self, request: Request) -> Response:
        serializer = NotificationChoiceSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        PersonSettings.objects.update_or_create(
            person=cast(User, request.user), defaults=serializer.validated_data
        )
        return self.get(request)
