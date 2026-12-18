"""`makemigrations` that writes an extension's column into the module that declares it."""

from django.core.management.commands.makemigrations import Command as Base

from base.inheritance_migrations import ExtendingAutodetector


class Command(Base):
    autodetector = ExtendingAutodetector
