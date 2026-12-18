"""`migrate` whose "changes not reflected" check knows extension columns."""

from django.core.management.commands.migrate import Command as Base

from base.inheritance_migrations import ExtendingAutodetector


class Command(Base):
    autodetector = ExtendingAutodetector
