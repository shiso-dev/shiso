"""SHISO settings. All deployment-specific values come from SHISO_* environment variables.

A missing required variable raises ImproperlyConfigured naming the variable, never its value.
"""

import os
import sys
import tomllib
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

from base.accounts import permission_files
from base.accounts.level_sets import enum_groups
from shiso.modules import addon_dirs_from, load_modules, select_loaded, wanted_add_ons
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
        "OPTIONS": {"connect_timeout": 2},  # readiness must answer fast when PostgreSQL is down
    }
}

TEMPORAL_ADDRESS = _env("SHISO_TEMPORAL_ADDRESS")
TEMPORAL_NAMESPACE = _env("SHISO_TEMPORAL_NAMESPACE", "default")

SHISO_BASE_URL = _env("SHISO_BASE_URL", "http://localhost:8000").rstrip("/")
# Cookies are Secure only when the public URL is https, so plain-http dev still works.
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = SHISO_BASE_URL.startswith("https://")

# Core modules come from platform/, add-ons from the folders in SHISO_ADDONS_PATH (os.pathsep
# separated; empty by default). An add-on loads only when its `Module` row in the database says
# installed (`shiso.modules.wanted_add_ons`); core modules always load.
_ADDON_DIRS = addon_dirs_from(os.environ.get("SHISO_ADDONS_PATH", ""))
sys.path.extend(str(d) for d in _ADDON_DIRS if str(d) not in sys.path)
_SERIES = ".".join(
    tomllib.loads((BASE_DIR.parent / "pyproject.toml").read_text())["project"]["version"].split(
        "."
    )[:2]
)
SHISO_FOUND_MODULES = load_modules(BASE_DIR, _ADDON_DIRS, _SERIES)  # every module in the folders
# With no add-on folder there is nothing to ask the database, so nothing here can fail to start.
SHISO_MODULES = select_loaded(
    SHISO_FOUND_MODULES,
    BASE_DIR,
    wanted_add_ons(DATABASES["default"], _env("SHISO_LOAD_ADDONS", "installed"))
    if _ADDON_DIRS
    else set(),
)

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
    "rest_framework",
    "drf_spectacular",
]
INSTALLED_APPS = [*THIRD_PARTY_APPS, *(app for module in SHISO_MODULES for app in module.apps)]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "shiso.middleware.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "allauth.account.middleware.AccountMiddleware",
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
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR.parent / "dist/static"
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
ACCOUNT_FORMS = {"login": "base.accounts.forms.LoginForm"}
ACCOUNT_SESSION_REMEMBER = (
    True  # every session survives a browser close; session_timeout.py ends it
)
ACCOUNT_LOGIN_METHODS = {"username"}
ACCOUNT_SIGNUP_FIELDS = ["username*", "email*", "password1*", "password2*"]
ACCOUNT_EMAIL_VERIFICATION = "none"  # no mail is sent yet
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "SHISO"
# "Trust this browser" at the code step skips the code next time (decision 0138).
MFA_TRUST_ENABLED = True
MFA_TRUST_COOKIE_AGE = timedelta(days=30)
MFA_TRUST_COOKIE_HTTPONLY = True
MFA_TRUST_COOKIE_SAMESITE = "Lax"
MFA_FORMS = {"authenticate": "base.accounts.forms.AuthenticateForm"}
MFA_ADAPTER = "base.accounts.adapters.MFAAdapter"  # encrypts TOTP secrets at rest
SHISO_MFA_ENCRYPTION_KEY = _env("SHISO_MFA_ENCRYPTION_KEY")  # Fernet key
try:
    Fernet(SHISO_MFA_ENCRYPTION_KEY)  # fail at startup, not at the first TOTP login
except ValueError:
    raise ImproperlyConfigured(
        "SHISO_MFA_ENCRYPTION_KEY must be a Fernet key (32 url-safe base64-encoded bytes)"
    ) from None

# Anything but a local debug run is a real deployment: refuse the .env.example placeholders there.
_ZERO_FERNET_KEY = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_REAL_INSTALL = SHISO_BASE_URL.startswith("https://") or (
    not DEBUG
    and (
        urlsplit(SHISO_BASE_URL).hostname not in _LOCAL_HOSTS
        or any(h not in _LOCAL_HOSTS for h in ALLOWED_HOSTS)
    )
)
if _REAL_INSTALL:
    for _name, _value in (
        ("SHISO_SECRET_KEY", SECRET_KEY),
        ("SHISO_DB_PASSWORD", str(DATABASES["default"]["PASSWORD"])),
        ("SHISO_MFA_ENCRYPTION_KEY", SHISO_MFA_ENCRYPTION_KEY),
    ):
        if _value.startswith("change-me") or _value == _ZERO_FERNET_KEY:
            raise ImproperlyConfigured(f"{_name} still has its .env.example placeholder value")

# Shared by all workers: allauth's TOTP replay protection and rate limits live in the cache, so a
# per-process memory cache would let a code be replayed on another worker.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "shiso_cache",
    },
}

# An agent with no authenticated request for this long is stale and offered no task (section 6.2).
SHISO_AGENT_STALE_SECONDS = _env_int("SHISO_AGENT_STALE_SECONDS", 90)

# How often an agent samples the host and its probes, in seconds (decision 0170, point 1): one
# installation setting, never below 30 s (the agent clamps the same way).
SHISO_SAMPLE_INTERVAL_SECONDS = max(30, _env_int("SHISO_SAMPLE_INTERVAL_SECONDS", 60))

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

# Agent steps (A5): how long a task issued by a workflow lives, and whether the worker creates the
# Temporal Schedule that sweeps expired leases every minute (decision 0026). The tests switch the
# schedule off for every worker but their own, because it sweeps whatever database the worker uses.
SHISO_TASK_QUEUE = _env("SHISO_TASK_QUEUE", "shiso-operations-v1")
SHISO_AGENT_TASK_TTL_SECONDS = _env_int("SHISO_AGENT_TASK_TTL_SECONDS", 600)
SHISO_LEASE_SWEEP_SCHEDULE = _env_bool("SHISO_LEASE_SWEEP_SCHEDULE", True)

# Whether the worker creates the Temporal Schedule that re-scans every host with adopted resources
# every 15 minutes (decision 0045). The tests switch it off like the lease sweep.
SHISO_DISCOVERY_SCHEDULE = _env_bool("SHISO_DISCOVERY_SCHEDULE", True)

# Whether the worker creates the Temporal Schedules of the prune jobs (decision 0170, AR51). The
# tests switch it off like the lease sweep: a schedule prunes whatever database its worker uses.
SHISO_PRUNE_SCHEDULES = _env_bool("SHISO_PRUNE_SCHEDULES", True)

# Grants of these roles count only once the user has a TOTP authenticator (comma-separated).
SHISO_MFA_REQUIRED_ROLES = [
    r.strip() for r in _env("SHISO_MFA_REQUIRED_ROLES", "administrator").split(",") if r.strip()
]

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

ROOT_URLCONF = "shiso.urls"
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
    "DEFAULT_THROTTLE_RATES": {"global_search": "60/min"},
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
    "VERSION": tomllib.loads((BASE_DIR.parent / "pyproject.toml").read_text())["project"][
        "version"
    ],
    "PREPROCESSING_HOOKS": ["shiso.openapi.api_endpoints"],
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "shiso.openapi.optional_scope_fields",
    ],
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "NavigationKindEnum": "shiso.openapi.navigation_kinds",
        **enum_groups(
            permission_files.read(SHISO_MODULES)
        ),  # one enum per distinct permission level set
        "SettingTypeEnum": "shiso.openapi.setting_types",
        "OperationStateEnum": "shiso.openapi.operation_states",
        "OperationStatusEnum": "shiso.openapi.operation_statuses",
        "ResourceStatusEnum": "discovery.read_serializers.RESOURCE_STATES",
        "AttentionKindEnum": "shiso.attention.KINDS",
        "EnvironmentKindEnum": "shiso.openapi.environment_kinds",
    },
}

# The apply step (`manage.py apply_modules`, run by hand as the schema owner): where it keeps the
# database backup it takes first (kept, never pruned: retention is an owner question), the free
# space it needs there, and the command that builds the browser bundle into `{out}`.
SHISO_BACKUP_DIR = _env("SHISO_BACKUP_DIR", "")
SHISO_BACKUP_MIN_FREE_MB = _env_int("SHISO_BACKUP_MIN_FREE_MB", 1024)
SHISO_BUNDLE_COMMAND = _env("SHISO_BUNDLE_COMMAND", "npm --prefix web run build -- --outDir {out}")
