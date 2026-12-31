{
    "name": "server_config",
    "version": "0.0.1.0.0",
    "summary": "Signed orders for changes on an Odoo server",
    "author": "The SHISO Authors",
    "license": "LGPL-3.0-only",
    "depends": ["base", "fleet", "discovery", "mail"],
    "data": [
        "data/audit_auditeventtype_data.xml",
        "views/agents_host_views.xml",
        "views/tenancy_environment_views.xml",
        "views/operations_operation_views.xml",
    ],
    "contract": 1,
}
