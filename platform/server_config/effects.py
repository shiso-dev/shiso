"""The effects a deploy plan gets from what the operation kept of a check: one for each file or
link that changes. A pure function of the kept answer, so planning again gives the same."""

from typing import Any

from django.core.exceptions import ValidationError


def plan_effects(kept: dict[str, Any]) -> list[dict[str, Any]]:
    if refused := kept.get("reason") or kept.get("problems"):
        raise ValidationError(refused)
    wanted = kept["wanted"]
    reach = {"shared": kept["shared"], "unassigned": kept["unassigned"]}
    effects = [
        {
            "effect": "server_change",
            "what": "release_link",
            "file": f"/opt/shiso/envs/{kept['environment']}/current",
            "before": kept["release"],
            "after": wanted["release"],
            **reach,
        }
    ]
    folders = wanted["addons_path"]
    if folders is None or folders == kept["addons_path"]:
        return effects
    if "addons_path_reason" in kept:
        raise ValidationError(kept["addons_path_reason"])
    return [
        *effects,
        {
            "effect": "server_change",
            "what": "addons_path",
            "file": kept["conf"],
            "before": kept["addons_path"],
            "after": folders,
            "odoo_conf_fingerprint": kept["odoo_conf_fingerprint"],
            **reach,
        },
    ]
