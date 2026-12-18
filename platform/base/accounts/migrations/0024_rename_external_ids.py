# ruff: noqa: E501  (a table of names)
"""Rename the external IDs of data records to Odoo's naming (decision 0165).

`ExternalId.name` is how a data file finds its row again; the table maps each old name to the new
one, per module. It is the whole list of data records, and a test keeps it equal to the data files.
"""

from django.db import migrations

EXTERNAL_ID_RENAMES = {
    "base": {
        "role_administrator": "accounts_role_administrator",
        "role_developer": "accounts_role_developer",
        "role_operations": "accounts_role_operations",
        "role_functional_consultant": "accounts_role_functional_consultant",
        "capability_administrator_view_inventory": "accounts_rolecapability_administrator_view_inventory",
        "capability_developer_view_inventory": "accounts_rolecapability_developer_view_inventory",
        "capability_operations_view_inventory": "accounts_rolecapability_operations_view_inventory",
        "capability_functional_consultant_view_inventory": "accounts_rolecapability_functional_consultant_view_inventory",
        "capability_administrator_view_logs": "accounts_rolecapability_administrator_view_logs",
        "capability_developer_view_logs": "accounts_rolecapability_developer_view_logs",
        "capability_operations_view_logs": "accounts_rolecapability_operations_view_logs",
        "capability_functional_consultant_view_logs": "accounts_rolecapability_functional_consultant_view_logs",
        "capability_administrator_manage_source": "accounts_rolecapability_administrator_manage_source",
        "capability_developer_manage_source": "accounts_rolecapability_developer_manage_source",
        "capability_operations_manage_source": "accounts_rolecapability_operations_manage_source",
        "capability_functional_consultant_manage_source": "accounts_rolecapability_functional_consultant_manage_source",
        "capability_administrator_deploy_nonprod": "accounts_rolecapability_administrator_deploy_nonprod",
        "capability_developer_deploy_nonprod": "accounts_rolecapability_developer_deploy_nonprod",
        "capability_operations_deploy_nonprod": "accounts_rolecapability_operations_deploy_nonprod",
        "capability_functional_consultant_deploy_nonprod": "accounts_rolecapability_functional_consultant_deploy_nonprod",
        "capability_administrator_initiate_prod_deploy": "accounts_rolecapability_administrator_initiate_prod_deploy",
        "capability_developer_initiate_prod_deploy": "accounts_rolecapability_developer_initiate_prod_deploy",
        "capability_operations_initiate_prod_deploy": "accounts_rolecapability_operations_initiate_prod_deploy",
        "capability_functional_consultant_initiate_prod_deploy": "accounts_rolecapability_functional_consultant_initiate_prod_deploy",
        "capability_administrator_approve_prod_change": "accounts_rolecapability_administrator_approve_prod_change",
        "capability_developer_approve_prod_change": "accounts_rolecapability_developer_approve_prod_change",
        "capability_operations_approve_prod_change": "accounts_rolecapability_operations_approve_prod_change",
        "capability_functional_consultant_approve_prod_change": "accounts_rolecapability_functional_consultant_approve_prod_change",
        "capability_administrator_record_staging_acceptance": "accounts_rolecapability_administrator_record_staging_acceptance",
        "capability_developer_record_staging_acceptance": "accounts_rolecapability_developer_record_staging_acceptance",
        "capability_operations_record_staging_acceptance": "accounts_rolecapability_operations_record_staging_acceptance",
        "capability_functional_consultant_record_staging_acceptance": "accounts_rolecapability_functional_consultant_record_staging_acceptance",
        "capability_administrator_trigger_backup": "accounts_rolecapability_administrator_trigger_backup",
        "capability_developer_trigger_backup": "accounts_rolecapability_developer_trigger_backup",
        "capability_operations_trigger_backup": "accounts_rolecapability_operations_trigger_backup",
        "capability_functional_consultant_trigger_backup": "accounts_rolecapability_functional_consultant_trigger_backup",
        "capability_administrator_restore_new_nonprod": "accounts_rolecapability_administrator_restore_new_nonprod",
        "capability_developer_restore_new_nonprod": "accounts_rolecapability_developer_restore_new_nonprod",
        "capability_operations_restore_new_nonprod": "accounts_rolecapability_operations_restore_new_nonprod",
        "capability_functional_consultant_restore_new_nonprod": "accounts_rolecapability_functional_consultant_restore_new_nonprod",
        "capability_administrator_overwrite_prod": "accounts_rolecapability_administrator_overwrite_prod",
        "capability_developer_overwrite_prod": "accounts_rolecapability_developer_overwrite_prod",
        "capability_operations_overwrite_prod": "accounts_rolecapability_operations_overwrite_prod",
        "capability_functional_consultant_overwrite_prod": "accounts_rolecapability_functional_consultant_overwrite_prod",
        "capability_administrator_download_prod_backup": "accounts_rolecapability_administrator_download_prod_backup",
        "capability_developer_download_prod_backup": "accounts_rolecapability_developer_download_prod_backup",
        "capability_operations_download_prod_backup": "accounts_rolecapability_operations_download_prod_backup",
        "capability_functional_consultant_download_prod_backup": "accounts_rolecapability_functional_consultant_download_prod_backup",
        "capability_administrator_restart_service": "accounts_rolecapability_administrator_restart_service",
        "capability_developer_restart_service": "accounts_rolecapability_developer_restart_service",
        "capability_operations_restart_service": "accounts_rolecapability_operations_restart_service",
        "capability_functional_consultant_restart_service": "accounts_rolecapability_functional_consultant_restart_service",
        "capability_administrator_container_shell": "accounts_rolecapability_administrator_container_shell",
        "capability_developer_container_shell": "accounts_rolecapability_developer_container_shell",
        "capability_operations_container_shell": "accounts_rolecapability_operations_container_shell",
        "capability_functional_consultant_container_shell": "accounts_rolecapability_functional_consultant_container_shell",
        "capability_administrator_postgres_console": "accounts_rolecapability_administrator_postgres_console",
        "capability_developer_postgres_console": "accounts_rolecapability_developer_postgres_console",
        "capability_operations_postgres_console": "accounts_rolecapability_operations_postgres_console",
        "capability_functional_consultant_postgres_console": "accounts_rolecapability_functional_consultant_postgres_console",
        "capability_administrator_host_terminal": "accounts_rolecapability_administrator_host_terminal",
        "capability_developer_host_terminal": "accounts_rolecapability_developer_host_terminal",
        "capability_operations_host_terminal": "accounts_rolecapability_operations_host_terminal",
        "capability_functional_consultant_host_terminal": "accounts_rolecapability_functional_consultant_host_terminal",
        "capability_administrator_configure_access": "accounts_rolecapability_administrator_configure_access",
        "capability_developer_configure_access": "accounts_rolecapability_developer_configure_access",
        "capability_operations_configure_access": "accounts_rolecapability_operations_configure_access",
        "capability_functional_consultant_configure_access": "accounts_rolecapability_functional_consultant_configure_access",
        "capability_administrator_discover_hosts": "accounts_rolecapability_administrator_discover_hosts",
        "capability_administrator_adopt_inventory": "accounts_rolecapability_administrator_adopt_inventory",
        "capability_developer_discover_hosts": "accounts_rolecapability_developer_discover_hosts",
        "capability_developer_adopt_inventory": "accounts_rolecapability_developer_adopt_inventory",
        "capability_operations_discover_hosts": "accounts_rolecapability_operations_discover_hosts",
        "capability_operations_adopt_inventory": "accounts_rolecapability_operations_adopt_inventory",
        "capability_functional_consultant_discover_hosts": "accounts_rolecapability_functional_consultant_discover_hosts",
        "capability_functional_consultant_adopt_inventory": "accounts_rolecapability_functional_consultant_adopt_inventory",
        "capability_administrator_add_servers": "accounts_rolecapability_administrator_add_servers",
        "capability_developer_add_servers": "accounts_rolecapability_developer_add_servers",
        "capability_operations_add_servers": "accounts_rolecapability_operations_add_servers",
        "capability_functional_consultant_add_servers": "accounts_rolecapability_functional_consultant_add_servers",
        "partner_installation": "tenancy_partnerinstallation_singleton",
        "event_api_denied": "audit_auditeventtype_api_denied",
        "event_api_token_issued": "audit_auditeventtype_api_token_issued",
        "event_api_token_revoked": "audit_auditeventtype_api_token_revoked",
        "event_client_created": "audit_auditeventtype_client_created",
        "event_client_updated": "audit_auditeventtype_client_updated",
        "event_grant_created": "audit_auditeventtype_grant_created",
        "event_grant_revoked": "audit_auditeventtype_grant_revoked",
        "event_invitation_created": "audit_auditeventtype_invitation_created",
        "event_list_exported": "audit_auditeventtype_list_exported",
        "event_mfa_added": "audit_auditeventtype_mfa_added",
        "event_mfa_failed": "audit_auditeventtype_mfa_failed",
        "event_mfa_removed": "audit_auditeventtype_mfa_removed",
        "event_mfa_reset": "audit_auditeventtype_mfa_reset",
        "event_mfa_trust_forgotten": "audit_auditeventtype_mfa_trust_forgotten",
        "event_mfa_used": "audit_auditeventtype_mfa_used",
        "event_person_created": "audit_auditeventtype_person_created",
        "event_person_deactivated": "audit_auditeventtype_person_deactivated",
        "event_person_permission_changed": "audit_auditeventtype_person_permission_changed",
        "event_person_reactivated": "audit_auditeventtype_person_reactivated",
        "event_person_updated": "audit_auditeventtype_person_updated",
        "event_retention_server_errors_pruned": "audit_auditeventtype_retention_server_errors_pruned",
        "event_role_capability_changed": "audit_auditeventtype_role_capability_changed",
        "event_saved_filter_changed": "audit_auditeventtype_saved_filter_changed",
        "event_saved_filter_created": "audit_auditeventtype_saved_filter_created",
        "event_saved_filter_deleted": "audit_auditeventtype_saved_filter_deleted",
        "event_service_account_created": "audit_auditeventtype_service_account_created",
        "event_service_account_deactivated": "audit_auditeventtype_service_account_deactivated",
        "event_session_idle_expired": "audit_auditeventtype_session_idle_expired",
        "event_session_max_expired": "audit_auditeventtype_session_max_expired",
        "event_session_limits_changed": "audit_auditeventtype_session_limits_changed",
        "event_setup_admin_created": "audit_auditeventtype_setup_admin_created",
    },
    "discovery": {
        "event_discovery_proposal_accepted": "audit_auditeventtype_discovery_proposal_accepted",
        "event_discovery_proposal_rejected": "audit_auditeventtype_discovery_proposal_rejected",
        "event_discovery_resource_accepted": "audit_auditeventtype_discovery_resource_accepted",
        "event_discovery_resource_edited": "audit_auditeventtype_discovery_resource_edited",
        "event_discovery_resource_rejected": "audit_auditeventtype_discovery_resource_rejected",
        "event_discovery_resource_unadopted": "audit_auditeventtype_discovery_resource_unadopted",
        "event_discovery_scan_failed": "audit_auditeventtype_discovery_scan_failed",
        "event_discovery_scan_recorded": "audit_auditeventtype_discovery_scan_recorded",
        "event_retention_rescans_pruned": "audit_auditeventtype_retention_rescans_pruned",
    },
    "fleet": {
        "event_agent_enrolled": "audit_auditeventtype_agent_enrolled",
        "event_agent_key_rotated": "audit_auditeventtype_agent_key_rotated",
        "event_agent_reenrolled": "audit_auditeventtype_agent_reenrolled",
        "event_agent_task_needs_attention": "audit_auditeventtype_agent_task_needs_attention",
        "event_enrollment_token_issued": "audit_auditeventtype_enrollment_token_issued",
        "event_host_created": "audit_auditeventtype_host_created",
        "event_host_revoked": "audit_auditeventtype_host_revoked",
        "event_host_updated": "audit_auditeventtype_host_updated",
        "event_approval_granted": "audit_auditeventtype_approval_granted",
        "event_approval_invalidated": "audit_auditeventtype_approval_invalidated",
        "event_lease_expired": "audit_auditeventtype_lease_expired",
        "event_lease_reconciled": "audit_auditeventtype_lease_reconciled",
        "event_operation_canceled": "audit_auditeventtype_operation_canceled",
        "event_operation_created": "audit_auditeventtype_operation_created",
        "event_operation_failed": "audit_auditeventtype_operation_failed",
        "event_operation_failed_by_hand": "audit_auditeventtype_operation_failed_by_hand",
        "event_operation_plan_revised": "audit_auditeventtype_operation_plan_revised",
        "event_operation_rejected": "audit_auditeventtype_operation_rejected",
        "event_operation_retried": "audit_auditeventtype_operation_retried",
    },
    "workflows": {
        "event_workflow_signal_rejected": "audit_auditeventtype_workflow_signal_rejected",
    },
}


def rename(apps, reverse):
    ExternalId = apps.get_model("accounts", "ExternalId")
    for module, names in EXTERNAL_ID_RENAMES.items():
        for old, new in names.items():
            old, new = (new, old) if reverse else (old, new)
            ExternalId.objects.filter(module=module, name=old).update(name=new)


def forward(apps, schema_editor):
    rename(apps, reverse=False)


def backward(apps, schema_editor):
    rename(apps, reverse=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0023_rename_fleet_agents_keys"),
    ]

    operations = [migrations.RunPython(forward, backward)]
