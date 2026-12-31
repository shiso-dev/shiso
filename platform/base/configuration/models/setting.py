import re
from collections.abc import Sequence
from typing import Any

from django.db import models

from base.configurable import LEVELS, PROTECTS_SHISO, SERVER
from base.tenancy.models import Environment

INT, BOOL, TEXT, CHOICE, TIME = "int", "bool", "text", "choice", "time"
TRUE_WORDS, FALSE_WORDS = ("true", "1"), ("false", "0")
TIME_OF_DAY = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
MAX_HELP = 320  # one to three short sentences, shown in a tooltip
# Its field in an API has "__" for each dot, so no key can take another's field or a record's own.
KEY_NAME = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*(\.[a-z][a-z0-9]*(_[a-z0-9]+)*)+")


class Setting(models.Model):
    """One value an administrator may change in the browser (assumed option C).

    A module declares it in a data file (`<record model="configuration.Setting">`): key, label,
    help, type, default, a suggested minimum and maximum, and whether it is `sensitive` (a security
    setting). The declaration follows the release. `value` stays empty until someone changes it and
    no file may name it, so an upgrade never overwrites a choice. Read it with `settings_value`.

    Decision 0173: the suggested range only warns. `floor` and `ceiling` are the limits of what
    can work at all (a count below 1, a task that outlives the agent's own cap); nothing outside
    them is stored.

    `levels` names the records that can have a value of their own (client, project, environment,
    server); a setting without levels has one value for everybody. `section` is the subject it
    belongs to, `heading` and `sequence` its place there; without one it stands on Configuration.

    `environment_types` names the types of environment for which it has a value of its own, on every
    level and for everybody. Its global values then stand in `type_values`, by type, and `value`
    stays empty; `type_defaults` names the start values that differ from `default`.
    """

    natural_key_fields = ("key",)

    class Type(models.TextChoices):
        INT = INT, "Whole number"
        BOOL = BOOL, "Yes or no"
        TEXT = TEXT, "Text"
        CHOICE = CHOICE, "Choice"
        TIME = TIME, "Time of day"

    key = models.CharField(max_length=100, unique=True)
    label = models.CharField(max_length=200)
    help = models.TextField(blank=True, default="")  # required of a declaration
    type = models.CharField(max_length=10, choices=Type.choices)
    choices = models.JSONField(default=list, blank=True)  # value and label, for the type `choice`
    default = models.CharField(max_length=500, blank=True)
    minimum = models.IntegerField(null=True, blank=True)  # suggested
    maximum = models.IntegerField(null=True, blank=True)  # suggested
    floor = models.IntegerField(default=1)  # a whole number below this cannot work
    ceiling = models.IntegerField(null=True, blank=True)  # a whole number above this cannot work
    zero_word = models.CharField(max_length=50, blank=True)  # shown for 0, such as "No limit"
    sensitive = models.BooleanField(default=False)  # a security setting: the stronger warning
    section = models.CharField(max_length=50, blank=True)
    heading = models.CharField(max_length=100, blank=True)
    sequence = models.PositiveIntegerField(default=10)
    levels = models.JSONField(default=list, blank=True)
    environment_types = models.JSONField(default=list, blank=True)
    type_defaults = models.JSONField(default=dict, blank=True)
    value = models.CharField(max_length=500, blank=True, null=True)
    type_values = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["key"]

    def __str__(self) -> str:
        return self.key

    def parse(self, raw: str) -> int | bool | str:
        """The typed value of `raw`; ValueError says what is wrong (only an impossible value)."""
        if self.type == BOOL:
            if raw.lower() not in (*TRUE_WORDS, *FALSE_WORDS):
                raise ValueError("must be true or false")
            return raw.lower() in TRUE_WORDS
        if self.type == INT:
            return self._whole_number(raw)
        if self.type == TIME and not TIME_OF_DAY.fullmatch(raw):
            raise ValueError("must be a time such as 02:00")
        if self.type == CHOICE and raw not in (values := [value for value, _ in self.choices]):
            raise ValueError(f"must be one of {', '.join(values)}")
        return raw

    def _whole_number(self, raw: str) -> int:
        try:
            number = int(raw)
        except ValueError:
            raise ValueError("must be a whole number") from None
        if number < self.floor:
            raise ValueError(f"must be at least {self.floor:,}")
        if self.ceiling is not None and number > self.ceiling:
            raise ValueError(f"must be at most {self.ceiling:,}")
        return number

    @classmethod
    def declaration_error(cls, values: dict[str, Any]) -> str | None:
        """What is wrong with a declared setting (checked by the data loader), or None."""
        checks = (
            cls.text_error, cls.choices_error, cls.levels_error, cls.types_error, cls.default_error,
            cls.zero_error,
        )  # fmt: skip
        return next((problem for check in checks if (problem := check(values))), None)

    @staticmethod
    def text_error(values: dict[str, Any]) -> str | None:
        key, text = values.get("key", ""), values.get("help", "")
        if not key:
            return "a setting needs its key"
        if not KEY_NAME.fullmatch(key) or key.rsplit(".", 1)[1] in Environment.Kind.values:
            return f"{key}: a key is words with dots between, no __, no environment type last"
        if not values.get("type"):
            return f"{key} needs its type"
        if chosen := sorted({"value", "type_values"} & values.keys()):
            return f"{key}: {chosen[0]} is chosen by an administrator, never declared"
        if text.splitlines() != [text.strip()] or not text.endswith("."):
            return f"{key} needs a help text: whole sentences with a full stop, no line break"
        if len(text) > MAX_HELP:
            return f"{key} has a help text of more than {MAX_HELP} characters"
        return None

    @staticmethod
    def choices_error(values: dict[str, Any]) -> str | None:
        choices = values.get("choices", [])
        if (values.get("type") == CHOICE) != bool(choices):
            return "a setting of the type choice needs choices, and no other has them"
        if not isinstance(choices, list) or not all(
            isinstance(pair, (list, tuple))
            and len(pair) == 2
            and all(isinstance(text, str) and text for text in pair)
            for pair in choices
        ):
            return "choices takes a list of value and label"
        if len({value for value, _ in choices}) != len(choices):
            return "choices names a value twice"
        return None

    @staticmethod
    def names_error(values: dict[str, Any], field: str, allowed: Sequence[str]) -> str | None:
        """What `levels` and `environment_types` have in common."""
        key, names = values.get("key", ""), values.get(field, [])
        if not isinstance(names, list):
            return f"{field} takes a list"
        if unknown := [name for name in names if name not in allowed]:
            return f"unknown name {unknown[0]!r} in {field} (expected {', '.join(allowed)})"
        if len(set(names)) != len(names):
            return f"{field} names {next(n for n in names if names.count(n) > 1)!r} twice"
        if names and not values.get("section"):
            return f"a setting with {field} needs a section"
        if names and key in PROTECTS_SHISO:
            return f"{key} protects SHISO, so it has one value for everybody"
        return None

    @classmethod
    def levels_error(cls, values: dict[str, Any]) -> str | None:
        if problem := cls.names_error(values, "levels", LEVELS):
            return problem
        key, levels = values.get("key", ""), values.get("levels", [])
        if SERVER in levels and len(levels) > 1 and key not in Environment.setting_servers():
            return f"{key} has the level server beside another, but no module says which server"
        return None

    @classmethod
    def types_error(cls, values: dict[str, Any]) -> str | None:
        if problem := cls.names_error(values, "environment_types", Environment.Kind.values):
            return problem
        types, defaults = values.get("environment_types", []), values.get("type_defaults", {})
        if not isinstance(defaults, dict) or not all(isinstance(v, str) for v in defaults.values()):
            return f"type_defaults takes a text for each type, not {defaults!r}"
        if unknown := [name for name in defaults if name not in types]:
            return f"type_defaults names {unknown[0]!r}, which is not in environment_types"
        return None

    @classmethod
    def default_error(cls, values: dict[str, Any]) -> str | None:
        low, high = values.get("minimum"), values.get("maximum")
        if low is not None and high is not None and low > high:
            return "minimum is above maximum"
        setting = cls(**values)
        for name, raw in {"": setting.default, **setting.type_defaults}.items():
            try:
                setting.parse(raw)
            except ValueError as exc:
                return f"default {f'for {name} ' if name else ''}{exc}"
        return None

    @staticmethod
    def zero_error(values: dict[str, Any]) -> str | None:
        can_be_0 = values.get("type") == INT and values.get("floor", 1) <= 0
        if values.get("zero_word") and not can_be_0:
            return "zero_word is for a whole number that can be 0 (floor)"
        return None

    def start(self, environment_type: str = "") -> str:
        """What counts until somebody chooses a value."""
        return str(self.type_defaults.get(environment_type, self.default))

    def chosen(self, environment_type: str = "") -> str | None:
        """The global value somebody chose, for one type if the setting differs by type."""
        return self.type_values.get(environment_type) if environment_type else self.value

    def unchosen(self, environment_type: str = "") -> str:
        """What counts for everybody without `chosen`. A value chosen before the setting had types
        counts for each type without one of its own."""
        if environment_type and self.value is not None:
            return self.value
        return self.start(environment_type)

    def text(self, environment_type: str = "") -> str:
        """The global value as it is stored: for one type if the setting differs by type."""
        chosen = self.chosen(environment_type)
        return self.unchosen(environment_type) if chosen is None else chosen

    @property
    def current(self) -> str:
        return self.text()

    def outside_range(self, raw: str) -> bool:
        """Is the whole number `raw` outside the suggested range? (Other types have none.)"""
        if self.type != INT:
            return False
        number = int(raw)
        return (self.minimum is not None and number < self.minimum) or (
            self.maximum is not None and number > self.maximum
        )

    @property
    def warning_level(self) -> str:
        """ "" inside the suggested range, else how strongly to warn."""
        return self.range_level if self.outside_range(self.current) else ""

    @property
    def range_level(self) -> str:
        """How strongly a value outside the suggested range is warned about: "" without a range,
        else "range", or "security" for a sensitive setting."""
        if self.type != INT or (self.minimum is None and self.maximum is None):
            return ""
        return "security" if self.sensitive else "range"

    @property
    def warning(self) -> str:
        return self.warning_text if self.warning_level else ""

    @property
    def range_text(self) -> str:
        """The suggested range in words (the one wording)."""
        low, high = self.minimum, self.maximum
        span = (
            f"{low:,} to {high:,}"
            if low is not None and high is not None
            else f"at least {low:,}"
            if low is not None
            else f"at most {high:,}"
        )
        return f"Suggested: {span}."

    @property
    def warning_text(self) -> str:
        """The sentence shown when a value is outside the suggested range."""
        if self.sensitive:
            return f"{self.range_text} It is a security setting, so check it before you keep it."
        return f"{self.range_text} You can still save it."
