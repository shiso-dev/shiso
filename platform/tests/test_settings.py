import pytest
from cryptography.fernet import Fernet

from base.tests.environment import FAKE_ENV

LOAD = "from django.conf import settings; settings.SECRET_KEY"


@pytest.mark.parametrize("name", sorted(k for k in FAKE_ENV if k != "SHISO_ALLOWED_HOSTS"))
def test_missing_required_variable_names_it_but_leaks_no_value(run_python, name):
    proc = run_python(LOAD, drop=(name,))
    assert proc.returncode != 0
    assert "ImproperlyConfigured" in proc.stderr
    assert name in proc.stderr
    for value in FAKE_ENV.values():
        assert value not in proc.stdout + proc.stderr


def test_empty_secret_key_counts_as_missing(run_python):
    proc = run_python(LOAD, SHISO_SECRET_KEY="  ")
    assert proc.returncode != 0
    assert "SHISO_SECRET_KEY" in proc.stderr


def test_bad_port_names_variable_not_value(run_python):
    proc = run_python(LOAD, SHISO_DB_PORT="not-a-port")
    assert proc.returncode != 0
    assert "SHISO_DB_PORT" in proc.stderr
    assert "not-a-port" not in proc.stderr


def test_bad_log_level_names_variable(run_python):
    proc = run_python(LOAD, SHISO_LOG_LEVEL="loud")
    assert proc.returncode != 0
    assert "SHISO_LOG_LEVEL" in proc.stderr


def test_log_level_and_file_apply(run_python, tmp_path):
    log = tmp_path / "shiso.log"
    code = (
        "import django, logging; django.setup(); "
        "logging.getLogger('shiso.probe').debug('probe-debug'); "
        "logging.getLogger('django.server').info('probe-server'); "
        "print(logging.getLogger().level)"
    )
    proc = run_python(code, SHISO_LOG_LEVEL="debug", SHISO_LOG_FILE=str(log))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["10"]
    # The root logger and Django's own, each in stderr and in the file.
    for line in ("probe-debug", "probe-server"):
        assert line in proc.stderr
        assert line in log.read_text()


def test_secure_defaults(run_python):
    code = (
        "from django.conf import settings as s; "
        "print(s.DEBUG, s.ALLOWED_HOSTS, s.DATABASES['default']['PORT'], s.TEMPORAL_NAMESPACE)"
    )
    proc = run_python(code, drop=("SHISO_ALLOWED_HOSTS",))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["False", "[]", "5432", "default"]


def test_malformed_mfa_key_fails_at_startup(run_python):
    proc = run_python(LOAD, SHISO_MFA_ENCRYPTION_KEY="not-a-fernet-key")
    assert proc.returncode != 0
    assert "SHISO_MFA_ENCRYPTION_KEY must be Fernet keys" in proc.stderr
    assert "not-a-fernet-key" not in proc.stderr


@pytest.mark.parametrize(
    ("name", "placeholder"),
    [
        ("SHISO_SECRET_KEY", "change-me-django-secret-key-long-random-string"),
        ("SHISO_DB_PASSWORD", "change-me-app"),
        ("SHISO_MFA_ENCRYPTION_KEY", "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="),
        ("SHISO_VAULT_KEYS", "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjI="),
        ("SHISO_IDEMPOTENCY_KEYS", "MzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzMzM="),
        ("SHISO_SECRET_KEY_FALLBACKS", "change-me-old-secret-key"),
        # not of .env.example: the published key of base/tests/test_backup_recovery_key.py
        ("SHISO_RECOVERY_KEY", "c2hpc28tZG9jdW1lbnRlZC1leGFtcGxlLWtleS0wMDE="),
    ],
)
def test_https_deployment_refuses_env_example_placeholders(run_python, name, placeholder):
    real_key = "MTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTE="  # a valid, non-placeholder Fernet key
    env = {"SHISO_BASE_URL": "https://shiso.example", "SHISO_MFA_ENCRYPTION_KEY": real_key}
    proc = run_python(LOAD, **(env | {name: placeholder}))
    assert proc.returncode != 0
    assert f"{name} still has its .env.example placeholder value" in proc.stderr
    assert placeholder not in proc.stderr


def test_placeholders_stay_allowed_over_plain_http(run_python):
    proc = run_python(LOAD, SHISO_SECRET_KEY="change-me-for-dev", SHISO_BASE_URL="http://localhost")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("other", ["SHISO_VAULT_KEYS", "SHISO_IDEMPOTENCY_KEYS"])
def test_a_key_of_one_purpose_is_never_the_key_of_another(run_python, other):
    """AR51: the idempotency store once reused the MFA key; each purpose now has its own."""
    proc = run_python(LOAD, **{other: FAKE_ENV["SHISO_MFA_ENCRYPTION_KEY"]})
    assert proc.returncode != 0
    assert "must not share a key" in proc.stderr
    assert FAKE_ENV["SHISO_MFA_ENCRYPTION_KEY"] not in proc.stderr


def test_a_malformed_vault_key_fails_at_startup_without_printing_it(run_python):
    proc = run_python(LOAD, SHISO_VAULT_KEYS="not-a-fernet-key")
    assert proc.returncode != 0
    assert "SHISO_VAULT_KEYS must be Fernet keys" in proc.stderr
    assert "not-a-fernet-key" not in proc.stderr


@pytest.mark.parametrize("between", ["\n", " ", ";", ""])
@pytest.mark.parametrize("name", ["SHISO_RECOVERY_KEY", "SHISO_VAULT_KEYS"])
def test_two_keys_without_a_comma_are_refused_not_read_as_one(run_python, name, between):
    one, two = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    proc = run_python(LOAD, **{name: f"{one}{between}{two}"})
    assert proc.returncode != 0 and f"{name} must be Fernet keys" in proc.stderr
    assert one not in proc.stderr and two not in proc.stderr
    both = run_python(LOAD, **{name: f"{one}, {two}"})
    assert both.returncode == 0, both.stderr


def test_a_key_in_the_ordinary_base64_letters_still_starts(run_python):
    assert run_python(LOAD, SHISO_VAULT_KEYS="+/" * 21 + "8=").returncode == 0
