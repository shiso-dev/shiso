"""S3 storage: what its record means for rclone, and the few signed requests that rclone has no
command for: the lock of a bucket, the list of versions, the version and date of one object, and
deleting one version."""

import datetime as dt
import hashlib
import hmac
import html
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, replace
from http.client import HTTPException, HTTPSConnection, RemoteDisconnected
from typing import Any
from urllib.parse import quote

from base.backup_storage.connection import StorageError, read_endpoint
from base.backup_storage.kinds import Kind, register
from base.backup_storage.models import Destination
from base.backup_storage.rclone import TOOK_TOO_LONG, UNREACHABLE, Remote, Storage, sentence

REGION = "us-east-1"  # what a storage without regions expects in a signature
BODY_LIMIT = 64 * 1024
LIST_LIMIT = 2 * 1024 * 1024  # one page of 1,000 versions
MOST_VERSIONS = 500_000  # under one prefix; read at each use
BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", re.ASCII)
PLAIN = re.compile(r"[\x21-\x7e]+")  # a header and an environment variable can hold it

NO_LOCK = "The bucket has no lock."
NO_VERSIONS = "The bucket does not keep versions."
NO_DEFAULT = "The bucket has a lock, but no time that counts for every file."
GOVERNANCE = "The lock can be bypassed (governance mode)."
NOT_ALLOWED = "The login may not read the lock of the bucket."
NOT_LOCKED = "The storage did not lock the test file as the bucket says."
DELETED = "The storage let SHISO delete a locked file."
NO_LIST = "The storage gave no readable list of its files."
NOT_LISTED = "SHISO could not list the versions of the files in the bucket."
NO_FILE_LOCK = "The login may not read the lock of a file."


def remote(destination: Destination, secret: str) -> Remote:
    folder, place = destination.folder.strip("/"), read_endpoint(destination.endpoint)
    return Remote(
        place=place,
        root=f"{destination.bucket}/{folder}" if folder else destination.bucket,
        options={
            "type": "s3",
            "provider": "Other",
            "env_auth": "false",
            "endpoint": f"https://{place}",  # as it was read: the forwarder compares the name
            "region": destination.region or REGION,
            "force_path_style": "true",  # so there is exactly one host
            "no_check_bucket": "true",  # never make one
        },
        secrets={"access_key_id": destination.access_key_id, "secret_access_key": secret},
    )


def clean(values: dict[str, Any]) -> dict[str, str]:
    wrong = {}
    try:
        read_endpoint(values["endpoint"])
    except StorageError as error:
        wrong["endpoint"] = str(error)
    if not BUCKET.fullmatch(values["bucket"]):
        wrong["bucket"] = "A bucket's name has 3 to 63 small letters, digits, dots and dashes."
    folder = values["folder"].strip("/")
    if not folder.isprintable() or (folder and {"", ".", ".."} & set(folder.split("/"))):
        wrong["folder"] = "Use a folder inside the bucket, such as backups/odoo."
    if values["region"] and not PLAIN.fullmatch(values["region"]):
        wrong["region"] = "Use the region's short name, such as eu-central-1."
    if not PLAIN.fullmatch(values["access_key_id"]):
        wrong["access_key_id"] = "Enter the access key ID as the storage shows it."
    return wrong


# signed requests ---------------------------------------------------------------------------------


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def signed(
    method: str,
    host: str,
    path: str,
    query: Mapping[str, str],
    headers: Mapping[str, str],
    *,
    region: str,
    login: tuple[str, str],
    now: dt.datetime,
) -> tuple[str, dict[str, str]]:
    """The query as it is sent and every header, signed (AWS Signature Version 4, no body)."""
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    empty = hashlib.sha256(b"").hexdigest()
    every = {**headers, "host": host, "x-amz-content-sha256": empty, "x-amz-date": stamp}
    names = ";".join(sorted(every))
    asked = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(query.items()))
    lines = "".join(f"{name}:{every[name]}\n" for name in sorted(every))
    request = "\n".join([method, path, asked, lines, names, empty])
    scope = f"{day}/{region}/s3/aws4_request"
    text = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(request.encode()).hexdigest()}"
    key = f"AWS4{login[1]}".encode()
    for part in (day, region, "s3", "aws4_request"):
        key = _hmac(key, part)
    signature = _hmac(key, text).hex()
    who = f"Credential={login[0]}/{scope}"
    every["authorization"] = f"AWS4-HMAC-SHA256 {who},SignedHeaders={names},Signature={signature}"
    return asked, every


@dataclass(frozen=True)
class Answer:
    status: int
    headers: Mapping[str, str]
    text: str
    whole: bool = True  # nothing was left unread

    def value(self, tag: str) -> str:
        """The first `<tag>` of the answer. Read as text: a parser could be made to do more."""
        found = re.search(rf"<{tag}>\s*([A-Za-z0-9]{{1,60}})\s*</{tag}>", self.text)
        return found[1] if found else ""


def connection_to(storage: Storage) -> HTTPSConnection:
    """One connection to the storage through the forwarder; it can be asked again and again, by one
    thread at a time."""
    place = storage.remote.place
    context = ssl.create_default_context()
    link = HTTPSConnection("127.0.0.1", storage.port, timeout=storage.left(), context=context)
    link.set_tunnel(place.host, place.port)
    return link


def _ask(
    storage: Storage, method: str, key: str, query: Mapping[str, str],
    link: HTTPSConnection | None = None, most: int = BODY_LIMIT, **headers: str,
) -> Answer:  # fmt: skip
    """`link`: a connection that stays open for the next question; else one for this alone."""
    options, secrets, place = storage.remote.options, storage.remote.secrets, storage.remote.place
    bucket = storage.remote.root.partition("/")[0]
    path = "/" + quote(f"{bucket}/{key}" if key else bucket)
    asked, every = signed(
        method, str(place), path, query, {k.replace("_", "-"): v for k, v in headers.items()},
        region=options["region"],
        login=(secrets["access_key_id"], secrets["secret_access_key"]),
        now=dt.datetime.now(dt.UTC),
    )  # fmt: skip
    one = link or connection_to(storage)
    url = f"{path}?{asked}" if asked else path
    try:
        one.timeout = storage.left()
        if (kept := one.sock) is not None:
            kept.settimeout(one.timeout)
        try:
            one.request(method, url, headers=every)
            found = one.getresponse()
        except (RemoteDisconnected, ConnectionError):
            if kept is None:
                raise
            one.close()  # the storage ended the connection while it waited: once more
            one.request(method, url, headers=every)
            found = one.getresponse()
        data = found.read(most + 1)
        status, said = found.status, {k.lower(): v for k, v in found.getheaders()}
        if not found.isclosed():
            one.close()
    except TimeoutError:
        one.close()
        raise StorageError(TOOK_TOO_LONG) from None
    except (OSError, HTTPException, ValueError, OverflowError):  # the last two: a bad chunk size
        one.close()
        storage.left()  # cut at the end of the whole time: say that
        raise StorageError(UNREACHABLE) from None
    finally:
        if link is None:
            one.close()
    return Answer(status, said, data[:most].decode(errors="replace"), len(data) <= most)


def _failed(storage: Storage, answer: Answer) -> StorageError:
    secrets = tuple(storage.remote.secrets.values())
    return StorageError(sentence(answer.value("Code") or f"HTTP {answer.status}", secrets))


@dataclass(frozen=True)
class Lock:
    mode: str  # GOVERNANCE, COMPLIANCE, or empty without a rule for every file
    days: int


def bucket_lock(storage: Storage) -> Lock | None:
    answer = _ask(storage, "GET", "", {"object-lock": ""})
    if answer.status == 404 and answer.value("Code") != "NoSuchBucket":
        return None
    if answer.status != 200:
        raise _failed(storage, answer)
    if answer.value("ObjectLockEnabled") != "Enabled":
        return None
    days, years = (answer.value(tag) for tag in ("Days", "Years"))
    long = int(days) if days.isdecimal() else int(years) * 365 if years.isdecimal() else 0
    return Lock(answer.value("Mode"), long)


@dataclass(frozen=True)
class Version:
    id: str
    mode: str
    until: dt.datetime | None  # when the lock of this version ends


def _date(text: str) -> dt.datetime | None:
    """A date as a storage wrote it, in UTC; None when it is none."""
    try:
        found = dt.datetime.fromisoformat(text)
        return found.astimezone(dt.UTC) if found.tzinfo else found.replace(tzinfo=dt.UTC)
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class Listed:
    """One version of one file, or the marker that hides it."""

    name: str
    id: str
    modified: dt.datetime
    marker: bool
    etag: str = ""  # of what the version holds; empty when the storage says none
    size: str = ""


def _optional(text: str, tag: str) -> str:
    """What stands in the first `<tag>`; empty without one."""
    _, _, rest = text.partition(f"<{tag}>")
    value, closed, _ = rest.partition(f"</{tag}>")
    try:
        return html.unescape(value) if closed else ""
    except ValueError:  # a character number with thousands of digits
        raise StorageError(NO_LIST) from None


def _part(text: str, tag: str) -> str:
    """The same, of a tag that must be there."""
    if f"<{tag}>" not in text or f"</{tag}>" not in text:
        raise StorageError(NO_LIST)
    return _optional(text, tag)


def _page(text: str, prefix: str, name: str) -> list[Listed]:
    """The versions of one answer, all under `prefix`, which stands for `name`. The text is cut at
    the opening tags: a pattern could be made to take forever."""
    found = []
    for tag in ("Version", "DeleteMarker"):
        for one in text.split(f"<{tag}>")[1:]:
            body, closed, _ = one.partition(f"</{tag}>")
            key, modified = _part(body, "Key"), _date(_part(body, "LastModified"))
            if not closed or not key.startswith(prefix) or modified is None:
                raise StorageError(NO_LIST)
            relative = name + key.removeprefix(prefix)
            version = _part(body, "VersionId")
            found.append(
                Listed(
                    relative, version, modified, tag == "DeleteMarker",
                    _optional(body, "ETag"), _optional(body, "Size"),
                )
            )  # fmt: skip
    return found


def versions(storage: Storage, name: str, link: HTTPSConnection) -> list[Listed]:
    """Every version of every file whose name begins with `name`, or `StorageError`."""
    prefix = storage.remote_key(name)
    query = {"versions": "", "prefix": prefix, "max-keys": "1000"}
    found: list[Listed] = []
    seen: set[tuple[str, str]] = set()
    while True:
        answer = _ask(storage, "GET", "", query, link, LIST_LIMIT)
        if answer.status != 200:
            raise _failed(storage, answer)
        more = answer.value("IsTruncated")
        sound = answer.whole and "<ListVersionsResult" in answer.text
        if not sound or more not in ("true", "false"):
            raise StorageError(NO_LIST)
        page = _page(answer.text, prefix, name)
        found += page
        if more == "false":
            return found
        mark = (_part(answer.text, "NextKeyMarker"), _part(answer.text, "NextVersionIdMarker"))
        if not page or mark in seen or len(found) >= MOST_VERSIONS:
            raise StorageError(NO_LIST)
        seen.add(mark)
        query |= {"key-marker": mark[0], "version-id-marker": mark[1]}


def version_of(
    storage: Storage, name: str, version: str = "", link: HTTPSConnection | None = None
) -> Version | None:
    """What the storage says about one object, or about one version of it."""
    query = {"versionId": version} if version else {}
    answer = _ask(storage, "HEAD", storage.remote_key(name), query, link)
    if answer.status == 404:
        return None
    if answer.status != 200:
        raise _failed(storage, answer)
    until = _date(answer.headers.get("x-amz-object-lock-retain-until-date", ""))
    found = answer.headers.get("x-amz-version-id", "")
    mode = answer.headers.get("x-amz-object-lock-mode", "")
    return Version("" if found == "null" else found, mode, until)


def _retention(
    storage: Storage, name: str, version: str, link: HTTPSConnection | None
) -> tuple[str, dt.datetime | None]:
    """The mode and end of a version's lock, asked by itself. A storage leaves the headers out also
    for a login that may not read them: only this question tells the two apart."""
    query = {"retention": "", "versionId": version}
    answer = _ask(storage, "GET", storage.remote_key(name), query, link)
    if answer.status == 200:
        mode = _optional(answer.text, "Mode")
        if not answer.whole or mode not in ("COMPLIANCE", "GOVERNANCE"):
            raise StorageError(NO_FILE_LOCK)  # not an answer about a lock
        return mode, _date(_optional(answer.text, "RetainUntilDate"))
    if answer.status == 404 or answer.value("Code") == "NoSuchObjectLockConfiguration":
        return "", None
    if answer.status == 403:
        raise StorageError(NO_FILE_LOCK)
    raise _failed(storage, answer)


def lock_of_version(
    storage: Storage, name: str, version: str, link: HTTPSConnection | None = None
) -> Version | None:
    """`version_of`, and sure about the lock."""
    found = version_of(storage, name, version, link)
    if found is None or found.mode:
        return found
    mode, until = _retention(storage, name, version, link)
    return replace(found, mode=mode, until=until)


def delete_version(storage: Storage, name: str, version: str, *, bypass: bool = False) -> int:
    """The status of the storage's answer. `bypass` asks to pass over a lock that can be lifted."""
    more = {"x_amz_bypass_governance_retention": "true"} if bypass else {}
    key = storage.remote_key(name)
    return _ask(storage, "DELETE", key, {"versionId": version}, None, BODY_LIMIT, **more).status


# protection --------------------------------------------------------------------------------------


def look(storage: Storage) -> str:
    """What is missing for "Unchangeable" as the bucket describes itself; empty: nothing."""
    from base.backup_storage.services import needed_lock_days

    try:
        lock = bucket_lock(storage)
    except StorageError as error:
        if str(error) == sentence("AccessDenied"):
            return NOT_ALLOWED
        if str(error) == sentence("NoSuchBucket"):  # an answer, not silence
            return str(error)
        raise
    if lock is None:
        return NO_LOCK
    if not storage.keeps_versions():
        return NO_VERSIONS
    if not lock.mode:
        return NO_DEFAULT
    if lock.mode != "COMPLIANCE":
        return GOVERNANCE
    needed = needed_lock_days()
    if lock.days < needed:
        return f"The lock lasts {lock.days} days and must last at least {needed}."
    return ""


def prove(storage: Storage, name: str) -> tuple[str, str]:
    """The same, and tried out: the test file must be locked, and must stay when SHISO deletes its
    version, plainly and with the request to pass over the lock."""
    missing = look(storage)
    file = version_of(storage, name)
    if file is None or not file.id:
        return missing or NO_VERSIONS, ""
    answers = [delete_version(storage, name, file.id, bypass=bypass) for bypass in (False, True)]
    still = version_of(storage, name, file.id)
    until = f"{file.until:%Y-%m-%d}" if still and file.until else ""
    if missing:
        return missing, until
    if still is None or answers != [403, 403]:
        return DELETED, until
    return _unproven(storage, name, file), until


def _unproven(storage: Storage, name: str, file: Version) -> str:
    """What SHISO needs for its looks at a store and the test file does not give; empty: nothing."""
    link = connection_to(storage)
    listing = False
    try:
        if not file.mode:
            file = lock_of_version(storage, name, file.id, link) or file
        if not _locked_long_enough(file):
            return NOT_LOCKED
        listing = True
        listed = versions(storage, name, link)
    except StorageError as error:
        if str(error) in (UNREACHABLE, TOOK_TOO_LONG):
            raise  # no answer says nothing about the storage: the word stays as it was
        return NOT_LISTED if listing else str(error)
    finally:
        link.close()
    own = any(one.id == file.id and not one.marker for one in listed)
    return "" if own else NOT_LISTED


def _locked_long_enough(file: Version) -> bool:
    from base.backup_storage.services import needed_lock_days

    least = dt.datetime.now(dt.UTC) + dt.timedelta(days=needed_lock_days() - 1)
    return file.mode == "COMPLIANCE" and file.until is not None and file.until >= least


register(Kind(key="s3", label="S3 storage", remote=remote, clean=clean, look=look, prove=prove))
