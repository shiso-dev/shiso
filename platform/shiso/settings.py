"""SHISO settings. All deployment-specific values come from SHISO_* environment variables.

A missing required variable raises ImproperlyConfigured naming the variable, never its value.
"""

import ipaddress
import itertools
import os
import re
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.core.checks.security.base import _check_secret_key  # type: ignore[attr-defined]
from django.core.exceptions import ImproperlyConfigured

from base.accounts import permission_files
from base.accounts.level_sets import enum_groups
from shiso.modules import (
    addon_dirs_from,
    api_names,
    base_only,
    load_modules,
    select_loaded,
    wanted_add_ons,
)
from shiso.staticfiles import cache_headers, immutable


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if file_name := os.environ.get(f"{name}_FILE", "").strip():  # Docker/Kubernetes secret files
        try:
            value = Path(file_name).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            value = ""
        if not value:
            raise ImproperlyConfigured(f"{name}_FILE points at a missing or empty file")
        return value
    if default is None:
        raise ImproperlyConfigured(f"Required environment variable {name} is not set")
    return default


def _env_bool(name: str, default: bool) -> bool:
    return _env(name, str(default)).lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = _env(name, str(default))
    try:
        return int(value)
    except ValueError:
        raise ImproperlyConfigured(f"Environment variable {name} must be an integer") from None


def _env_min_int(name: str, default: int, minimum: int) -> int:
    value = _env_int(name, default)
    if value < minimum:
        raise ImproperlyConfigured(f"Environment variable {name} must be at least {minimum}")
    return value


def _env_range(name: str, default: tuple[int, int]) -> tuple[int, int]:
    value = _env(name, f"{default[0]}-{default[1]}")
    try:
        low, high = (int(part) for part in value.split("-"))
    except ValueError:
        raise ImproperlyConfigured(f"Environment variable {name} must look like 1-1") from None
    if not 1 <= low <= high <= 65535:
        raise ImproperlyConfigured(f"Environment variable {name} must be min-max, 1 to 65535")
    return low, high


BASE_DIR = Path(__file__).resolve().parent.parent
# The live browser bundle; the apply step (`apply_modules`) builds a new one beside it and switches.
SHISO_WEB_DIST = Path(_env("SHISO_WEB_DIST", str(BASE_DIR.parent / "web" / "dist")))
SHISO_ASSETS_LIST = Path(  # what the Vite build reads: the browser files the modules list
    _env("SHISO_ASSETS_LIST", str(BASE_DIR.parent / "web" / ".shiso" / "assets.json"))
)

SECRET_KEY = _env("SHISO_SECRET_KEY")
DEBUG = _env_bool("SHISO_DEBUG", False)
ALLOWED_HOSTS = [h.strip() for h in _env("SHISO_ALLOWED_HOSTS", "").split(",") if h.strip()]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": _env("SHISO_DB_HOST"),
        "PORT": _env_int("SHISO_DB_PORT", 5432),
        "NAME": _env("SHISO_DB_NAME"),
        "USER": _env("SHISO_DB_USER"),
        "PASSWORD": _env("SHISO_DB_PASSWORD"),
        # connect_timeout and the pool's timeout: readiness must answer fast when PostgreSQL is down
        # (the pool alone would wait 30 s). The pool is Django's own (it cannot be combined with
        # CONN_MAX_AGE, which stays 0). Every SHISO process (web, the workers, dispatcher)
        # holds up to SHISO_DB_POOL_MAX_SIZE connections: all of them x that value, plus Temporal's
        # own, < max_connections. The main and the background worker each raise their own pool to
        # SHISO_WORKER_ACTIVITY_SLOTS + 1 when this value is lower (base/runner/worker.py), so count
        # each as that many.
        "OPTIONS": {
            "connect_timeout": 2,
            "pool": {
                "min_size": 1,
                "max_size": _env_min_int("SHISO_DB_POOL_MAX_SIZE", 10, 1),
                "timeout": 2,
            },
        },
    }
}
# The role that deletes from append-only tables (decision 0182 point 3): only rows past their keep
# period. Only a process that prunes needs its password.
if _PRUNE_PASSWORD := _env("SHISO_PRUNE_DB_PASSWORD", ""):
    DATABASES["prune"] = DATABASES["default"] | {
        "USER": "shiso_prune",
        "PASSWORD": _PRUNE_PASSWORD,
        "OPTIONS": {"connect_timeout": 2},
    }

TEMPORAL_ADDRESS = _env("SHISO_TEMPORAL_ADDRESS")
TEMPORAL_NAMESPACE = _env("SHISO_TEMPORAL_NAMESPACE", "default")
# The Git service (source.git_service): the one process that runs Git, reached by the worker only.
# It is handed keys, so SHISO guesses no address. Without one only repositories cannot be used.
SHISO_GIT_SERVICE = _env("SHISO_GIT_SERVICE", "")

SHISO_BASE_URL = _env("SHISO_BASE_URL", "http://localhost:8000").rstrip("/")
# Proxies in front of SHISO that append to X-Forwarded-For. allauth's rate limits then count the
# real client address and ignore entries a client forged. 0 trusts no header.
ALLAUTH_TRUSTED_PROXY_COUNT = _env_min_int("SHISO_TRUSTED_PROXY_COUNT", 0, 0)
# Cookies are Secure only when the public URL is https, so plain-http dev still works.
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = SHISO_BASE_URL.startswith("https://")
if SESSION_COOKIE_SECURE:  # https means a real deployment behind a TLS-terminating proxy
    CSRF_TRUSTED_ORIGINS = [SHISO_BASE_URL]
    SECURE_HSTS_SECONDS = 31536000
    if ALLAUTH_TRUSTED_PROXY_COUNT > 0:  # trust the scheme header only when a proxy is declared
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Development and browser tests only: the web process answers the bell's long poll itself, since no
# proxy sends it to the async process. Each held poll then takes a thread.
SHISO_LIVE_IN_WEB = _env_bool("SHISO_LIVE_IN_WEB", False)
if SHISO_LIVE_IN_WEB and SESSION_COOKIE_SECURE:
    raise ImproperlyConfigured(
        "SHISO_LIVE_IN_WEB is for development: with an https SHISO_BASE_URL the proxy sends "
        "/api/v1/bus to the async process"
    )
# Whether a page asks for live updates; without them it reads again with each page and on focus.
SHISO_LIVE = SESSION_COOKIE_SECURE or SHISO_LIVE_IN_WEB

# Core modules come from platform/, add-ons from the folders in SHISO_ADDONS_PATH (os.pathsep
# separated; empty by default). An add-on loads only when its `Module` row in the database says
# installed (`shiso.modules.wanted_add_ons`); core modules always load, except with
# SHISO_LOAD_ADDONS=none, which loads only `base`.
_ADDON_DIRS = addon_dirs_from(os.environ.get("SHISO_ADDONS_PATH", ""))
# The version, spelled as the release tag. Every module's version starts with its first two numbers.
_PYPROJECT = tomllib.loads((BASE_DIR.parent / "pyproject.toml").read_text())
SHISO_VERSION = _PYPROJECT["project"]["version"]
SHISO_SERIES = ".".join(SHISO_VERSION.split(".")[:2])
# Every module in the folders.
SHISO_FOUND_MODULES = load_modules(BASE_DIR, _ADDON_DIRS, SHISO_SERIES)
# With no add-on folder there is nothing to ask the database, so nothing here can fail to start.
_LOAD_ADDONS = _env("SHISO_LOAD_ADDONS", "installed")
SHISO_MODULES = (
    base_only(SHISO_FOUND_MODULES)
    if _LOAD_ADDONS == "none"
    else select_loaded(
        SHISO_FOUND_MODULES,
        BASE_DIR,
        wanted_add_ons(DATABASES["default"], _LOAD_ADDONS, SHISO_FOUND_MODULES)
        if _ADDON_DIRS
        else set(),
    )
)
# Only now, or psycopg's search for its optional parts could run a folder of the add-ons.
sys.path.extend(str(d) for d in _ADDON_DIRS if str(d) not in sys.path)

THIRD_PARTY_APPS = [
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "allauth.usersessions",
    "rest_framework",
    "drf_spectacular",
]
INSTALLED_APPS = [*THIRD_PARTY_APPS, *(app for module in SHISO_MODULES for app in module.apps)]

MIDDLEWARE = [
    "shiso.middleware.BodyLimitMiddleware",  # first: it refuses before anything reads the body
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "shiso.middleware.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "allauth.usersessions.middleware.UserSessionsMiddleware",
    "base.accounts.session_timeout.SessionTimeoutMiddleware",  # before the MFA gate: expiry ends it
    "base.accounts.middleware.RequireMfaEnrolmentMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "base/accounts/templates", SHISO_WEB_DIST],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "base.accounts.middleware.two_step_context",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

STATIC_URL = "/static/"
STATIC_ROOT = Path(_env("SHISO_STATIC_ROOT", str(BASE_DIR.parent / "dist/static")))
STATICFILES_DIRS = [
    ("tokens", BASE_DIR.parent / "web/src/tokens"),
    ("web/assets", SHISO_WEB_DIST / "assets"),
]
SHISO_STATIC_COLLECTED = _env_bool("SHISO_STATIC_COLLECTED", False)
WHITENOISE_USE_FINDERS = WHITENOISE_AUTOREFRESH = not SHISO_STATIC_COLLECTED
WHITENOISE_IMMUTABLE_FILE_TEST = immutable
WHITENOISE_ADD_HEADERS_FUNCTION = cache_headers
# Favicons, web manifest and logo at the site root, where browsers look for them (decision 0080).
WHITENOISE_ROOT = BASE_DIR / "shiso/brand"
WHITENOISE_MIMETYPES = {".webmanifest": "application/manifest+json"}  # else octet-stream
# The filestore: files people attach to messages, by checksum (`mail.attachments`). A backup of
# SHISO needs this folder as well as the database.
MEDIA_ROOT = _env("SHISO_FILESTORE_DIR", str(BASE_DIR.parent / "filestore"))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "whitenoise.storage.CompressedManifestStaticFilesStorage"
            if SHISO_STATIC_COLLECTED
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        )
    },
}

# Login and MFA come from django-allauth (login by username); SHISO adds only the grant rule.
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "/"
ACCOUNT_LOGOUT_REDIRECT_URL = "account_login"
ACCOUNT_ADAPTER = "base.accounts.adapters.AccountAdapter"  # closes public sign-up
ACCOUNT_FORMS = {
    "login": "base.accounts.forms.LoginForm",
    "reauthenticate": "base.accounts.forms.ReauthenticateForm",
}
ACCOUNT_SESSION_REMEMBER = (
    True  # every session survives a browser close; session_timeout.py ends it
)
ACCOUNT_LOGIN_METHODS = {"username"}
ACCOUNT_SIGNUP_FIELDS = ["username*", "email*", "password1*", "password2*"]
ACCOUNT_EMAIL_VERIFICATION = "none"  # no mail is sent yet
# Without "code": allauth would also offer an e-mailed code to confirm who one is.
ACCOUNT_REAUTHENTICATION_METHODS = ("password", "mfa")
USERSESSIONS_TRACK_ACTIVITY = True  # last seen time and address of each session
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "SHISO"
# allauth's check guards sites with public sign-up (someone else's address, then two-step). SHISO
# has none, so an unconfirmed address must not keep a person from setting two-step up.
MFA_ALLOW_UNVERIFIED_EMAIL = True
# Remember me trusts the browser after a correct code (decision 0138); the cookie is allauth's own.
# Whether and for how long is a setting (base.mfa_trust_enabled, base.mfa_trust_days).
MFA_TRUST_COOKIE_HTTPONLY = True
MFA_TRUST_COOKIE_SAMESITE = "Lax"
MFA_FORMS = {
    "authenticate": "base.accounts.forms.AuthenticateForm",
    "reauthenticate": "base.accounts.forms.CodeReauthenticateForm",
    "activate_totp": "base.accounts.forms.ActivateTOTPForm",
}
MFA_ADAPTER = "base.accounts.adapters.MFAAdapter"  # encrypts TOTP secrets at rest


def _fernet_keys(name: str, default: str | None = None) -> list[str]:
    """Comma separated, newest first: during a rotation the old key follows the new one. With a
    `default` of "" there may be none."""
    text = _env(name) if default is None else _env(name, default)
    keys = [k.strip() for k in text.split(",") if k.strip()]
    if not keys and default == "":
        return []
    try:
        if not keys:
            raise ValueError(name)
        for key in keys:
            # Fernet itself skips a line break or space and takes two keys for one
            if not re.fullmatch(r"[A-Za-z0-9+/_-]{43}=", key):
                raise ValueError(name)
            Fernet(key)  # fail at startup, not at the first use
    except ValueError:
        raise ImproperlyConfigured(
            f"{name} must be Fernet keys (32 url-safe base64-encoded bytes, comma separated)"
        ) from None
    return keys


# The one key ring (AR51, SEC-11): one list per purpose, so no purpose reuses another's key.
# `base.vault.crypto` reads it; a rotation puts the new key first and keeps the old one until
# `rotate_secret_keys` has re-encrypted every row.
SHISO_KEYS = {
    "mfa": _fernet_keys("SHISO_MFA_ENCRYPTION_KEY"),  # TOTP secrets and recovery-code seeds
    "vault": _fernet_keys("SHISO_VAULT_KEYS"),
    "idempotency": _fernet_keys("SHISO_IDEMPOTENCY_KEYS"),
}
# Old Django keys keep sessions and signed links valid while SHISO_SECRET_KEY changes.
SECRET_KEY_FALLBACKS = [
    k.strip() for k in _env("SHISO_SECRET_KEY_FALLBACKS", "").split(",") if k.strip()
]
# Opens every backup: only the process of a backup job is given it (`base/runner/roles.py`). Read
# here so that no text the process writes shows it (`base.audit.redaction`).
# A replaced key stays behind the new one while a backup made with it is kept.
SHISO_RECOVERY_KEYS = _fernet_keys("SHISO_RECOVERY_KEY", "")
_PURPOSE_KEYS = {purpose.upper(): set(keys) for purpose, keys in SHISO_KEYS.items()}
_PURPOSE_KEYS["RECOVERY"] = set(SHISO_RECOVERY_KEYS)
for _a, _b in itertools.combinations(_PURPOSE_KEYS, 2):
    if _PURPOSE_KEYS[_a] & _PURPOSE_KEYS[_b]:
        raise ImproperlyConfigured(f"The {_a} and {_b} keys must not share a key")

# The .env.example Fernet keys (all zeros, 2s and 3s), and the published one of the tests.
_PLACEHOLDER_FERNET_KEYS = {
    "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjI=",
    "MzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzM=",
    "c2hpc28tZG9jdW1lbnRlZC1leGFtcGxlLWtleS0wMDE=",
}
# A public address, https, or anything but a local debug run is a real deployment.
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_OWN_NETWORK = (".localhost", ".test", ".internal", ".local", ".lan", ".home.arpa")


def _is_public(host: str) -> bool:
    """A name with a dot outside the own network's endings, or an address Python does not call
    private, loopback or link-local."""
    host = host.lower().strip("[].")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host and not host.endswith(_OWN_NETWORK)
    return not (address.is_private or address.is_loopback or address.is_link_local)


_BASE_HOST = urlsplit(SHISO_BASE_URL).hostname or ""
_PUBLIC_INSTALL = any(_is_public(host) for host in (_BASE_HOST, *ALLOWED_HOSTS))
_REAL_INSTALL = (
    SHISO_BASE_URL.startswith("https://")
    or _PUBLIC_INSTALL
    or (
        not DEBUG
        and (_BASE_HOST not in _LOCAL_HOSTS or any(h not in _LOCAL_HOSTS for h in ALLOWED_HOSTS))
    )
)
if _REAL_INSTALL:
    if _LOAD_ADDONS in ("none", "all"):
        raise ImproperlyConfigured(
            f"SHISO_LOAD_ADDONS={_LOAD_ADDONS} is only for tests and building an image: an "
            "installation loads the modules its database says are installed. Remove the variable"
        )
    for _name, _value in (
        ("SHISO_SECRET_KEY", SECRET_KEY),
        ("SHISO_DB_PASSWORD", str(DATABASES["default"]["PASSWORD"])),
        ("SHISO_PRUNE_DB_PASSWORD", _PRUNE_PASSWORD),
        *(("SHISO_MFA_ENCRYPTION_KEY", k) for k in SHISO_KEYS["mfa"]),
        *(("SHISO_VAULT_KEYS", k) for k in SHISO_KEYS["vault"]),
        *(("SHISO_IDEMPOTENCY_KEYS", k) for k in SHISO_KEYS["idempotency"]),
        *(("SHISO_RECOVERY_KEY", k) for k in SHISO_RECOVERY_KEYS),
        *(("SHISO_SECRET_KEY_FALLBACKS", k) for k in SECRET_KEY_FALLBACKS),
    ):
        if _value.startswith("change-me") or _value in _PLACEHOLDER_FERNET_KEYS:
            raise ImproperlyConfigured(f"{_name} still has its .env.example placeholder value")

# Named all together, so that one start shows everything there is to set.
_open: list[str] = []
if SHISO_BASE_URL.startswith("https://") and not ALLAUTH_TRUSTED_PROXY_COUNT:
    _open.append(
        "SHISO_TRUSTED_PROXY_COUNT is 0 with an https SHISO_BASE_URL: set it to the number of "
        "proxies in front of SHISO, 1 for one nginx, Caddy, Traefik or cloudflared, 2 for one "
        "behind the other"
    )
if _REAL_INSTALL:
    if DEBUG:
        _open.append("SHISO_DEBUG is on: remove it")
    if "*" in ALLOWED_HOSTS:
        _open.append("SHISO_ALLOWED_HOSTS contains *: list the names SHISO is reached by")
    if not _check_secret_key(SECRET_KEY):
        _open.append(
            "SHISO_SECRET_KEY is too weak: set a random one of at least 50 characters, at least 5 "
            "of them different, not starting with django-insecure-"
        )
if _PUBLIC_INSTALL and not SHISO_BASE_URL.startswith("https://"):
    _open.append(
        "SHISO is reached by a public name or address, so SHISO_BASE_URL must be its https "
        "address, starting with https://"
    )
elif not (_BASE_HOST and SHISO_BASE_URL.startswith(("http://", "https://"))):
    _open.append(
        "SHISO_BASE_URL must start with http:// or https:// and name a host, such as "
        "https://shiso.example.com"
    )
if _open:
    raise ImproperlyConfigured("; ".join(_open))

# Shared by all workers: allauth's TOTP replay protection and rate limits live in the cache, so a
# per-process memory cache would let a code be replayed on another worker.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "shiso_cache",
        # Above this number Django also deletes entries that still count.
        "OPTIONS": {"MAX_ENTRIES": 100_000},
    },
}

# Agent protocol ranges (agent-v1.md section 3, decision 0036), "min-max". An agent whose range
# overlaps ACCEPTED authenticates, heartbeats and gets observations; only one whose version on the
# wire is inside MUTATION gets mutations. MUTATION must lie inside ACCEPTED.
SHISO_AGENT_PROTOCOL_ACCEPTED = _env_range("SHISO_AGENT_PROTOCOL_ACCEPTED", (1, 1))
SHISO_AGENT_PROTOCOL_MUTATION = _env_range("SHISO_AGENT_PROTOCOL_MUTATION", (1, 1))
if not (
    SHISO_AGENT_PROTOCOL_ACCEPTED[0]
    <= SHISO_AGENT_PROTOCOL_MUTATION[0]
    <= SHISO_AGENT_PROTOCOL_MUTATION[1]
    <= SHISO_AGENT_PROTOCOL_ACCEPTED[1]
):
    raise ImproperlyConfigured(
        "SHISO_AGENT_PROTOCOL_MUTATION must lie inside SHISO_AGENT_PROTOCOL_ACCEPTED"
    )

# Where GET /agent/v1/dist/... serves the agent binary and its SHA-256 manifest from; filled by
# `manage.py build_agent_dist`. The default is the gitignored dist/ at the repo root.
SHISO_AGENT_DIST_DIR = Path(_env("SHISO_AGENT_DIST_DIR", str(BASE_DIR.parent / "dist")))

# Activity slots of the main Temporal worker, and of the background one (a free value). Each
# slot is a thread that may hold one Django DB connection, so keep slots well below the database's
# max_connections (the dev stack allows 300). Prunes have their own small worker.
SHISO_WORKER_ACTIVITY_SLOTS = _env_int("SHISO_WORKER_ACTIVITY_SLOTS", 32)

# Whether the worker creates the Temporal Schedule that sweeps expired leases every minute
# (decision 0026). The tests switch the schedule off for every worker but their own, because it
# sweeps whatever database the worker uses.
SHISO_TASK_QUEUE = _env("SHISO_TASK_QUEUE", "shiso-operations-v1")
SHISO_LEASE_SWEEP_SCHEDULE = _env_bool("SHISO_LEASE_SWEEP_SCHEDULE", True)

# Whether the worker creates the Temporal Schedule that re-scans every host with adopted resources
# every 15 minutes (decision 0045). The tests switch it off like the lease sweep.
SHISO_DISCOVERY_SCHEDULE = _env_bool("SHISO_DISCOVERY_SCHEDULE", True)

# Whether the worker creates the Temporal Schedules of the prune jobs (decision 0170, AR51). The
# tests switch it off like the lease sweep: a schedule prunes whatever database its worker uses.
SHISO_PRUNE_SCHEDULES = _env_bool("SHISO_PRUNE_SCHEDULES", True)

# Whether the worker creates the Temporal Schedules of the other commands (`command_job`): the alert
# rules, their messages, the heartbeat, the database size, the sample partitions. For the tests
# only, for the same reason: a real installation without them raises no alert.
SHISO_COMMAND_SCHEDULES = _env_bool("SHISO_COMMAND_SCHEDULES", True)

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    # the shortest length is a setting (base.password_min_length)
    {"NAME": "base.accounts.live_settings.SettingsMinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    # the words of this installation, and passwords known from a data leak
    {"NAME": "base.accounts.password_checks.OwnPasswordRules"},
]

# The async process (shiso.asgi, compose service `live`) serves only held requests.
ROOT_URLCONF = _env("SHISO_URLCONF", "shiso.urls")
# Agent requests carry no session, so the async process keeps only the middleware that sets
# headers, and every one of them is async-capable: a sync-only middleware would hold a thread for
# the whole of a held request.
LIVE_MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "shiso.middleware.ContentSecurityPolicyMiddleware",
    "allauth.account.middleware.AccountMiddleware",  # allauth refuses to start without it
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
if ROOT_URLCONF == "shiso.live_urls":
    MIDDLEWARE = LIVE_MIDDLEWARE
WSGI_APPLICATION = "shiso.wsgi.application"
ASGI_APPLICATION = "shiso.asgi.application"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

# Logs go to stderr, where a container's logs are read. SHISO_LOG_FILE adds a file; the dev
# container's main process follows it, so `docker logs` shows every process started with exec
# (deploy/dev/compose.yaml).
SHISO_LOG_LEVEL = _env("SHISO_LOG_LEVEL", "INFO").upper()
if SHISO_LOG_LEVEL not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
    raise ImproperlyConfigured(
        "Environment variable SHISO_LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL"
    )
_log_handlers: dict[str, dict[str, object]] = {
    "console": {"class": "logging.StreamHandler", "formatter": "plain", "filters": ["scrub"]}
}
if _log_file := _env("SHISO_LOG_FILE", ""):
    _log_handlers["file"] = {
        "class": "logging.FileHandler",
        "filename": _log_file,
        "delay": True,  # a missing directory reports on first write; start-up goes on
        "filters": ["scrub"],
        "formatter": "plain",
    }
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"scrub": {"()": "base.audit.redaction.ScrubFilter"}},
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s [%(process)d] %(message)s"}
    },
    "handlers": _log_handlers,
    "root": {"handlers": list(_log_handlers), "level": SHISO_LOG_LEVEL},
    # Django's own loggers do not propagate to the root; send them through the same handlers.
    "loggers": {
        name: {"handlers": list(_log_handlers), "level": SHISO_LOG_LEVEL, "propagate": False}
        for name in ("django", "django.server")
    },
}

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "base.accounts.lists.ListPagination",
    "DEFAULT_FILTER_BACKENDS": [
        "base.accounts.lists.ListSearchFilter",
        "base.accounts.lists.ListOrderingFilter",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "base.accounts.authentication.ApiTokenAuthentication",  # first: its 401 header applies
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["base.accounts.permissions.IsAuthenticated"],
    # JSON only: no browsable API (its HTML forms are not needed and widen the surface).
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "base.accounts.api.exception_handler",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "SHISO API",
    "VERSION": SHISO_VERSION,
    "PREPROCESSING_HOOKS": ["shiso.openapi.api_endpoints"],
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "shiso.openapi.optional_scope_fields",
    ],
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        **api_names(SHISO_MODULES),
        **enum_groups(
            permission_files.read(SHISO_MODULES)
        ),  # one enum per distinct permission level set
        "AttentionKindEnum": "shiso.attention.KINDS",
    },
}

# The apply step (`manage.py apply_modules`, run by hand as the schema owner): where it keeps the
# database backup it takes first (kept, never pruned: retention is an owner question), the free
# space it needs there, and the command that builds the browser bundle into `{out}`.
SHISO_BACKUP_DIR = _env("SHISO_BACKUP_DIR", "")
SHISO_BACKUP_MIN_FREE_MB = _env_int("SHISO_BACKUP_MIN_FREE_MB", 1024)
SHISO_BUNDLE_COMMAND = _env("SHISO_BUNDLE_COMMAND", "npm --prefix web run build -- --outDir {out}")
