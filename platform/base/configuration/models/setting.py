from typing import Any

from django.db import models

INT, BOOL, TEXT = "int", "bool", "text"
TRUE_WORDS, FALSE_WORDS = ("true", "1"), ("false", "0")


class Setting(models.Model):
    """One value an administrator may change in the browser (assumed option C).

    A module declares it in a data file (`<record model="configuration.Setting">`, in
    `noupdate="1"`): key, label, type, default, minimum and maximum. `value` stays empty until
    someone changes it, so an upgrade never overwrites a choice. Read it with `settings_value`.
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
    minimum = models.IntegerField(null=True, blank=True)
    maximum = models.IntegerField(null=True, blank=True)
    value = models.CharField(max_length=500, blank=True, null=True)

    class Meta:
        ordering = ["key"]

    def __str__(self) -> str:
        return self.key

    @staticmethod
    def parse(kind: str, minimum: int | None, maximum: int | None, raw: str) -> int | bool | str:
        """The typed value of `raw`; ValueError says what is wrong."""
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
        if minimum is not None and number < minimum:
            raise ValueError(f"must be at least {minimum}")
        if maximum is not None and number > maximum:
            raise ValueError(f"must be at most {maximum}")
        return number

    @classmethod
    def declaration_error(cls, values: dict[str, Any]) -> str | None:
        """What is wrong with a declared setting (checked by the data loader), or None."""
        low, high = values.get("minimum"), values.get("maximum")
        if low is not None and high is not None and low > high:
            return "minimum is above maximum"
        try:
            cls.parse(values.get("type", ""), low, high, values.get("default", ""))
        except ValueError as exc:
            return f"default {exc}"
        return None

    def typed(self) -> int | bool | str:
        raw = self.default if self.value is None else self.value
        return self.parse(self.type, self.minimum, self.maximum, raw)
