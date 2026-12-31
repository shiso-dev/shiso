"""Paths and the scrubbed environment that subprocess tests use (moved from tests/conftest.py)."""

from pathlib import Path

PLATFORM_DIR = Path(__file__).resolve().parents[2]

# Valid but fake configuration for subprocess tests, so they never depend on the real .env.
FAKE_ENV = {
    "SHISO_SECRET_KEY": "sentinel-secret-key-0123456789-abcdefghijklmnopqrstuvwxyz",  # fake
    "SHISO_ALLOWED_HOSTS": "localhost",
    "SHISO_DB_HOST": "db.invalid",
    "SHISO_DB_NAME": "sentinel_db",
    "SHISO_DB_USER": "sentinel_user",
    "SHISO_DB_PASSWORD": "sentinel-db-password-0123456789",
    "SHISO_TEMPORAL_ADDRESS": "temporal.invalid:7233",
    "SHISO_MFA_ENCRYPTION_KEY": "MTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTE=",  # fake
    "SHISO_VAULT_KEYS": "NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ0NDQ=",  # fake Fernet key
    "SHISO_IDEMPOTENCY_KEYS": "NTU1NTU1NTU1NTU1NTU1NTU1NTU1NTU1NTU1NTU1NTU=",  # fake Fernet key
}
