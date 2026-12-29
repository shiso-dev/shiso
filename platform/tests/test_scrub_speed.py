"""Masking takes linear time, and the linear patterns mask what the ones before them masked."""

import itertools
import re
import time

import pytest

from base.audit.redaction import scrub_error_text

# name: (start, the part that is repeated)
TEXTS = {
    "keys": ("", "Key ("),
    "open keys": ("", "Key (a)=("),
    "conflicts": ("Key (a)=(", ") conflicts with key ("),
    "partitions": ("", "key of the failing row contains ("),
    "open table names": ("", 'Key (a)=(1) is not present in table "'),
    "rows": ("", "Failing row contains ("),
    "row ends": ("Failing row contains (", ").')"),
    "words": ("", "word "),
    "hyphens": ("", "a-"),
    "dots": ("", "a."),
    "one word": ("", "a"),
    "password hyphens": ("", "password-"),
    "password words": ("", "password "),
    "open passwords": ("", "password='"),
    "token words": ("", "token token "),
    "addresses with a user": ("", "a://a:"),
    "addresses": ("", "a://a"),
    "empty users": ("", "a://:"),
    "addresses that end": ("", "a://a:b "),
    "bearers": ("", "bearer "),
    "spaces after bearer": ("bearer", " "),
    "open authorizations": ("", 'authorization="\n'),
    "spaces after authorization": ("authorization", " "),
    "spaces after password": ("password", " "),
    "api tokens": ("", "shiso_0a1b2c3d_"),
    "quotes": ("", "'\""),
    "mixture": ("", "Key (a)=( password-a://a: token="),
}


@pytest.mark.parametrize("name", TEXTS)
def test_masking_takes_linear_time(name):
    start, repeated = TEXTS[name]
    seconds = []
    # the small sizes first, so that a slow pattern fails soon; the limits are generous on purpose
    for size, limit in ((8_000, 1), (32_000, 1), (100_000, 3), (1_000_000, 20)):
        text = start + repeated * (size // len(repeated))
        begun = time.perf_counter()
        scrub_error_text(text)
        seconds.append(time.perf_counter() - begun)
        assert seconds[-1] < limit, (size, seconds)
    assert seconds[-1] < 30 * max(seconds[-2], 0.05), seconds  # ten times the text


# The two patterns as they were: slow, but they say what has to be masked.
BEFORE = (
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s:/@]*):[^\s@]*@"), r"\1:***@"),
    (
        re.compile(
            r"(?i)\b([\w-]*(?:password|passwd|pwd|secret|token|api[_-]?key)[\w-]*['\"]?\s*[:=]\s*)"
            r"('[^']*'|\"[^\"]*\"|[^\s&,;'\")]+)"
        ),
        r"\1***",
    ),
)
NAMES = [
    "password", "PASSWD", "pwd", "secret", "token", "api_key", "apikey", "my-db-password",
    "X-Api-Key", "client_secret", "--token", "a.secret", "1password", "passwordless-x", "user",
]  # fmt: skip
PAIRS = [
    "{n}=hunter2", "{n}: hunter2 next", "{n} = 'two words' after", '{n}="say \'it\'"',
    '{{"{n}": "hunter2", "a": 1}}', "'{n}': 'hunter2'", "?{n}=t0k&x=1", "{n}='never closed",
    "{n}\n=\n  hunter2", "{n}={n}=hunter2", "x{n}='a'{n}=b", "{n} hunter2", "{n}=;",
]  # fmt: skip
SCHEMES = ["postgresql", "https", "git+ssh", "x-http", "-a", "1http", "1.http", "Xhttp", "HTTP", ""]
ADDRESSES = [
    "{s}://ann:hunter2@db:5432/x", "see {s}://ann:p:w/?#@host and b@c", "{s}://:hunter2@host",
    "{s}://ann@host", "{s}://ann:hunter2", "{s}://ann:a@{s}://bo:b@host", "a@{s}://u:p@h",
    "{s}://x {s}://u:p@h", "1://{s}://u:p@h", "{s}://u/{s}://v:w@h", "é{s}://u:p@h",
    '{{"url": "{s}://u:p@h"}}', "password={s}://u:p@h",
]  # fmt: skip


def test_the_linear_patterns_mask_what_the_patterns_before_them_masked():
    texts = [p.format(n=n) for p, n in itertools.product(PAIRS, NAMES)]
    texts += [a.format(s=s) for a, s in itertools.product(ADDRESSES, SCHEMES)]
    texts += [f"{a}{b}" for a, b in zip(texts, reversed(texts), strict=True)]
    assert len(texts) >= 600
    for text in texts:
        before = text
        for pattern, masked in BEFORE:
            before = pattern.sub(masked, before)
        assert scrub_error_text(text) == before, text
