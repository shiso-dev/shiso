"""The cheap hasher stays in the tests."""

from django.conf import global_settings

from shiso import settings as product


def test_the_products_settings_name_no_weaker_password_hasher():
    named = getattr(product, "PASSWORD_HASHERS", global_settings.PASSWORD_HASHERS)
    assert named == global_settings.PASSWORD_HASHERS  # Django's first hasher, its default rounds
