"""A person's own sign-in sessions (allauth.usersessions): list them, end one. Never the key."""

from typing import Any

from allauth.usersessions.models import UserSession
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts import trusted_browsers


class OwnSessionSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    label = serializers.CharField()  # type: ignore[assignment]
    ip = serializers.CharField()
    created_at = serializers.DateTimeField()
    last_seen_at = serializers.DateTimeField()
    current = serializers.BooleanField()


class OwnSessionsSerializer(serializers.Serializer[Any]):
    sessions = OwnSessionSerializer(many=True)


class OwnSessionsView(APIView):
    @extend_schema(responses=OwnSessionsSerializer)
    def get(self, request: Request) -> Response:
        mine = request.session.session_key
        rows = UserSession.objects.purge_and_list(request.user)  # drops rows whose session is gone
        rows.sort(key=lambda row: (row.last_seen_at, row.pk), reverse=True)
        return Response(
            {
                "sessions": [
                    {
                        "id": row.pk,
                        "label": trusted_browsers.label_for(row.user_agent),
                        "ip": row.ip,
                        "created_at": row.created_at,
                        "last_seen_at": row.last_seen_at,
                        "current": row.session_key == mine,
                    }
                    for row in rows
                ]
            }
        )


class OwnSessionView(APIView):
    @extend_schema(request=None, responses={204: None})
    def delete(self, request: Request, pk: int) -> Response:
        row = UserSession.objects.filter(user=request.user, pk=pk).first()
        if row is None:
            raise Http404
        row.end()
        return Response(status=204)
