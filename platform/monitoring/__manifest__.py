{
    "name": "monitoring",
    "version": "0.0.1.0.0",
    "summary": "Health, metrics history, incidents and alerts for servers and environments",
    "author": "The SHISO Authors",
    "license": "AGPL-3.0-only",
    "depends": ["base", "fleet", "discovery"],
    "data": [
        "security/monitoring_permissions.xml",
        "data/accounts_rolecapability_data.xml",
        "data/audit_auditeventtype_data.xml",
        "data/configuration_setting_data.xml",
        "data/monitoring_metric_data.xml",
        "views/tenancy_environment_views.xml",
        "views/agents_host_views.xml",
        "views/monitoring_menus.xml",
    ],
    "contract": 1,
}
