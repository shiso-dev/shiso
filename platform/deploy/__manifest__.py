{
    "name": "deploy",
    "version": "0.0.1.0.0",
    "summary": "What a deploy of a project's code would do on an environment's Odoo",
    "author": "The SHISO Authors",
    "license": "LGPL-3.0-only",
    "depends": ["base", "fleet", "discovery", "workflows", "source", "server_config"],
    "data": [
        "security/ir.model.access.csv",
        "security/deploy_deployment_security.xml",
        "data/audit_auditeventtype_data.xml",
        "data/configuration_setting_data.xml",
        "views/deploy_menus.xml",
    ],
    "contract": 1,
}
