"""The password hasher of the tests: the real one with one round, because made-up passwords need no
protection and the real million rounds take a large part of every test run."""

from django.contrib.auth.hashers import PBKDF2PasswordHasher


class OneRound(PBKDF2PasswordHasher):
    iterations = 1
