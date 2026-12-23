"""Alert channels: one contract (`contract.py`), the core kinds, and the target check."""


def load() -> None:
    """Register the core kinds (called once, from the app config)."""
    from monitoring.channels import contract, email, in_app, webhook

    for kind in (in_app.InAppKind, email.EmailKind, webhook.WebhookKind):
        contract.register(kind)
