"""Helpers moved out of test_production_approval_code.py (MOD1 part 4b)."""

import pytest
from allauth.mfa.models import Authenticator

from .authority_helpers import world as world
from .invitations_grants_helpers import make_admin


@pytest.fixture
def setup(world):
    admin = make_admin()
    secret = Authenticator.objects.get(user=admin, type=Authenticator.Type.TOTP)
    from allauth.mfa.utils import decrypt

    return admin, decrypt(secret.data["secret"]), world
