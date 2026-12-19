{
    "name": "workflows",
    "version": "0.0.1.0.0",
    "summary": "Temporal workflows for scans, operations and sweeps",
    "author": "The SHISO Authors",
    "license": "AGPL-3.0-only",
    "depends": ["base", "fleet", "discovery", "monitoring"],  # DAT-4: it records the last good run
    "data": ["data/audit_auditeventtype_data.xml"],
    "contract": 1,
}
