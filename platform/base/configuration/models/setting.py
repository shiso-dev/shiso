from typing import Any

from django.db import models

INT, BOOL, TEXT = "int", "bool", "text"
TRUE_WORDS, FALSE_WORDS = ("true", "1"), ("false", "0")


class Setting(models.Model):
    """One value an administrator may change in the browser (assumed option C).

    A module declares it in a data file (`<record model="configuration.Setting">`, in
    `noupdate="1"`): key, label, type, default, a suggested minimum and maximum, and whether it is
    `sensitive` (a security setting). `value` stays empty until someone changes it, so an upgrade
    never overwrites a choice. Read it with `settings_value`.

    Decision 0173: the suggested range only warns. `floor` and `ceiling` are the limits of what
    can work at all (a count below 1, a task that outlives the agent's own cap); nothing outside
    them is stored.
    """

    natural_key_fields = ("key",)

    class Type(models.TextChoices):
        INT = INT, "Whole number"
        BOOL = BOOL, "Yes or no"
        TEXT = TEXT, "Text"

    key = models.CharField(max_length=100, unique=True)
    label = models.CharField(max_length=200)
    type = models.CharField(max_length=10, choices=Type.choices)
    default = models.CharField(max_length=500, blank=True)
    minimum = models.IntegerField(null=True, blank=True)  # suggested
    maximum = models.IntegerField(null=True, blank=True)  # suggested
    floor = models.IntegerField(default=1)  # a whole number below this cannot work
    ceiling = models.IntegerField(null=True, blank=True)  # a whole number above this cannot work
    sensitive = models.BooleanField(default=False)  # a security setting: the stronger warning
    value = models.CharField(max_length=500, blank=True, null=True)

    class Meta:
        ordering = ["key"]

    def __str__(self) -> str:
        return self.key

    @staticmethod
    def parse(kind: str, floor: int, ceiling: int | None, raw: str) -> int | bool | str:
        """The typed value of `raw`; ValueError says what is wrong (only an impossible value)."""
        if kind == BOOL:
            if raw.lower() not in (*TRUE_WORDS, *FALSE_WORDS):
                raise ValueError("must be yes or no (true or false)")
            return raw.lower() in TRUE_WORDS
        if kind != INT:
            return raw
        try:
            number = int(raw)
        except ValueError:
            raise ValueError("must be a whole number") from None
        if number < floor:
            raise ValueError(f"must be at least {floor}")
        if ceiling is not None and number > ceiling:
            raise ValueError(f"must be at most {ceiling}")
        return number

    @classmethod
    def declaration_error(cls, values: dict[str, Any]) -> str | None:
        """What is wrong with a declared setting (checked by the data loader), or None."""
        low, high = values.get("minimum"), values.get("maximum")
        if low is not None and high is not None and low > high:
            return "minimum is above maximum"
        try:
            cls.parse(
                values.get("type", ""),
                values.get("floor", 1),
                values.get("ceiling"),
                values.get("default", ""),
            )
        except ValueError as exc:
            return f"default {exc}"
        return None

    @property
    def current(self) -> str:
        return self.default if self.value is None else self.value

    def typed(self) -> int | bool | str:
        return self.parse(self.type, self.floor, self.ceiling, self.current)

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
        """ "" inside the suggested range, else "range", or "security" for a sensitive setting."""
        if not self.outside_range(self.current):
            return ""
        return "security" if self.sensitive else "range"

    @property
    def warning(self) -> str:
        return self.warning_text if self.warning_level else ""

    @property
    def warning_text(self) -> str:
        """The sentence shown when a value is outside the suggested range (the one wording)."""
        low, high = self.minimum, self.maximum
        span = (
            f"{low} to {high}"
            if low is not None and high is not None
            else f"at least {low}"
            if low is not None
            else f"at most {high}"
        )
        text = f"This value is outside the suggested range ({span})."
        if self.sensitive:
            return f"{text} It is a security setting, so check it before you keep it."
        return text
