{
    "name": "backup",
    "version": "0.0.1.0.0",
    "summary": "Backups of an Odoo's database and files, made on its own server",
    "author": "The SHISO Authors",
    "license": "LGPL-3.0-only",
    "depends": ["base", "fleet", "discovery", "workflows", "server_config"],
    "data": [
        "security/ir.model.access.csv",
        "security/backup_backup_security.xml",
        "security/backup_repository_security.xml",
        "data/audit_auditeventtype_data.xml",
        "data/configuration_setting_data.xml",
        "views/discovery_resource_views.xml",
        "views/backup_menus.xml",
    ],
    "contract": 1,
}
