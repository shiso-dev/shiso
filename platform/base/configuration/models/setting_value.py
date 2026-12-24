from typing import Any

from django.db import models

from base.configuration.models.setting import Setting


class SettingValue(models.Model):
    """The own value of one record for a setting that declares its level. Read it with
    `settings_value(key, record)`.

    `base` cannot name every model that has settings, so there is no foreign key to the record: its
    values are removed when it is deleted (`services.remove_own_values`).
    """

    setting = models.ForeignKey(Setting, on_delete=models.CASCADE, related_name="own_values")
    model = models.CharField(max_length=100)  # `app_label.Model`
    record_id = models.CharField(max_length=64)
    # Empty for a value that counts for every type; never NULL, which the unique key would let in
    # twice.
    environment_type = models.CharField(max_length=20, blank=True, default="")
    value = models.CharField(max_length=500)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["setting", "model", "record_id", "environment_type"],
                name="settingvalue_record_uniq",
            ),
            models.CheckConstraint(
                condition=~models.Q(value=""), name="settingvalue_value_not_empty"
            ),
        ]
        indexes = [models.Index(fields=["model", "record_id"], name="settingvalue_record_idx")]

    @classmethod
    def declaration_error(cls, values: dict[str, Any]) -> str:
        """The data loader asks; no file may bring one."""
        return "the own value of a record is chosen by an administrator, never declared"
