from base.http import Controller, route
from mail import preferences_api, thread_api

RECORD = "api/v1/mail/threads/<str:model>/<str:record_id>"


class Mail(Controller):
    preferences = route(
        "api/v1/mail/preferences",
        name="api-mail-preferences",
        view=preferences_api.NotificationPreferenceView.as_view(),
    )
    messages = route(
        f"{RECORD}/messages/", name="api-mail-messages", view=thread_api.MessagesView.as_view()
    )
    followers = route(
        f"{RECORD}/followers/", name="api-mail-followers", view=thread_api.FollowersView.as_view()
    )
    follower = route(
        f"{RECORD}/followers/<int:person>/",
        name="api-mail-follower",
        view=thread_api.FollowerView.as_view(),
    )
    mentions = route(
        f"{RECORD}/mentions/", name="api-mail-mentions", view=thread_api.MentionsView.as_view()
    )
    attachments = route(
        f"{RECORD}/attachments/",
        name="api-mail-attachments",
        view=thread_api.AttachmentsView.as_view(),
    )
    message = route(
        "api/v1/mail/messages/<int:pk>/",
        name="api-mail-message",
        view=thread_api.MessageView.as_view(),
    )
    download = route(
        "api/v1/mail/attachments/<int:pk>/download",
        name="api-mail-attachment-download",
        view=thread_api.FileView.as_view(),
    )
    preview = route(
        "api/v1/mail/attachments/<int:pk>/preview",
        name="api-mail-attachment-preview",
        view=thread_api.FileView.as_view(inline=True),
    )
