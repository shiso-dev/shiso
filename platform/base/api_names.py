"""The names base gives its choices in the OpenAPI file: enum name -> where its values are.

`settings.py` reads this file before the apps load, so nothing is imported at the top."""


def navigation_kinds() -> list[str]:
    from base.accounts.models import NavigationEntry

    return [kind for kind, _ in NavigationEntry.KIND_CHOICES]


def setting_types() -> list[tuple[str, str]]:
    from base.configuration.models import Setting

    return Setting.Type.choices


def environment_kinds() -> list[tuple[str, str]]:
    from base.tenancy.models import Environment

    return Environment.Kind.choices


ENUM_NAMES = {
    "NavigationKindEnum": "base.api_names.navigation_kinds",
    "SettingTypeEnum": "base.api_names.setting_types",
    "EnvironmentKindEnum": "base.api_names.environment_kinds",
}
