"""M06-5 (d), MR10 / SEC-14: Standard Webhooks v1. The signed text is `id.timestamp.body`
(HMAC-SHA256, base64, `v1,` prefix); up to two secrets are valid during a change; a receiver rejects
a timestamp more than 5 minutes off. `docs/api/alert-webhook.md` says how a receiver verifies."""

import datetime as dt
import re
from pathlib import Path

import pytest

from monitoring.tests.channel_helpers import (
    SPEC_BODY,
    SPEC_ID,
    SPEC_SECRET,
    SPEC_SIGNATURE,
    SPEC_TIMESTAMP,
    mod,
    whsec,
)

ROOT = Path(__file__).resolve().parents[3]
NOW = dt.datetime.fromtimestamp(SPEC_TIMESTAMP, dt.UTC)
OTHER = whsec(b"a different secret of 24 b")


def headers(
    signature: str, *, id: str = SPEC_ID, timestamp: int = SPEC_TIMESTAMP
) -> dict[str, str]:
    return {
        "webhook-id": id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": signature,
    }


def test_the_signature_matches_the_published_standard_webhooks_test_vector():
    assert mod("channels.webhook").sign([SPEC_SECRET], SPEC_ID, SPEC_TIMESTAMP, SPEC_BODY) == (
        SPEC_SIGNATURE
    )


def test_a_receiver_accepts_the_signature_it_was_given():
    verify = mod("channels.webhook").verify
    assert verify([SPEC_SECRET], headers(SPEC_SIGNATURE), SPEC_BODY, now=NOW)


def test_a_changed_body_fails_verification():
    assert not mod("channels.webhook").verify(
        [SPEC_SECRET], headers(SPEC_SIGNATURE), SPEC_BODY + " ", now=NOW
    )


def test_the_timestamp_is_covered_by_the_signature():
    """A signature over the body only would let an old message be replayed with a new timestamp."""
    webhook = mod("channels.webhook")
    assert webhook.sign([SPEC_SECRET], SPEC_ID, SPEC_TIMESTAMP + 1, SPEC_BODY) != SPEC_SIGNATURE
    assert not webhook.verify(
        [SPEC_SECRET], headers(SPEC_SIGNATURE, timestamp=SPEC_TIMESTAMP + 1), SPEC_BODY, now=NOW
    )


def test_the_message_id_is_covered_by_the_signature():
    assert mod("channels.webhook").sign(
        [SPEC_SECRET], SPEC_ID + "x", SPEC_TIMESTAMP, SPEC_BODY
    ) != (SPEC_SIGNATURE)


@pytest.mark.parametrize(
    ("offset", "accepted"),
    [(0, True), (299, True), (-299, True), (301, False), (-301, False), (3600, False)],
)
def test_a_timestamp_more_than_five_minutes_off_is_rejected(offset, accepted):
    sent_at = SPEC_TIMESTAMP
    signature = mod("channels.webhook").sign([SPEC_SECRET], SPEC_ID, sent_at, SPEC_BODY)
    now = NOW + dt.timedelta(seconds=offset)
    assert (
        mod("channels.webhook").verify([SPEC_SECRET], headers(signature), SPEC_BODY, now=now)
        is accepted
    )


def test_during_a_change_two_secrets_sign_and_either_verifies():
    webhook = mod("channels.webhook")
    both = webhook.sign([SPEC_SECRET, OTHER], SPEC_ID, SPEC_TIMESTAMP, SPEC_BODY)
    entries = both.split(" ")
    assert len(entries) == 2 and all(e.startswith("v1,") for e in entries)
    assert entries[0] == SPEC_SIGNATURE  # one entry per active secret, in order
    assert webhook.verify([SPEC_SECRET], headers(both), SPEC_BODY, now=NOW)  # the old receiver
    assert webhook.verify([OTHER], headers(both), SPEC_BODY, now=NOW)  # the new receiver
    assert not webhook.verify(
        [whsec(b"unrelated secret, 24 b..")], headers(both), SPEC_BODY, now=NOW
    )


def test_only_two_secrets_are_ever_active():
    with pytest.raises(ValueError):
        mod("channels.webhook").sign(
            [SPEC_SECRET, OTHER, whsec(b"third secret, 24 bytes..")],
            SPEC_ID,
            SPEC_TIMESTAMP,
            SPEC_BODY,
        )


def test_the_doc_exists_and_its_sample_verifies_the_way_a_receiver_would():
    doc = (ROOT / "docs/api/alert-webhook.md").read_text("utf-8")
    for header in ("webhook-id", "webhook-timestamp", "webhook-signature"):
        assert header in doc
    for word in ("id.timestamp.body", "HMAC-SHA256", "5 minutes", "incident_id", "resolved"):
        assert word in doc, word
    # the doc's worked sample: the line `secret:`, `id:`, `timestamp:`, `body:` and `signature:`
    fields = dict(re.findall(r"^(secret|id|timestamp|body|signature):\s*(.+)$", doc, re.MULTILINE))
    assert set(fields) == {"secret", "id", "timestamp", "body", "signature"}
    stamp = int(fields["timestamp"])
    assert mod("channels.webhook").verify(
        [fields["secret"]],
        headers(fields["signature"], id=fields["id"], timestamp=stamp),
        fields["body"],
        now=dt.datetime.fromtimestamp(stamp, dt.UTC),
    )
