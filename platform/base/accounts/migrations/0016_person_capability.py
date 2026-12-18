import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0015_user_is_archived"),
    ]

    operations = [
        migrations.CreateModel(
            name="PersonCapability",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("capability", models.CharField(choices=[('view_inventory', 'View Inventory'), ('view_logs', 'View Logs'), ('manage_source', 'Manage Source'), ('deploy_nonprod', 'Deploy Nonprod'), ('initiate_prod_deploy', 'Initiate Prod Deploy'), ('approve_prod_change', 'Approve Prod Change'), ('record_staging_acceptance', 'Record Staging Acceptance'), ('trigger_backup', 'Trigger Backup'), ('restore_new_nonprod', 'Restore New Nonprod'), ('overwrite_prod', 'Overwrite Prod'), ('download_prod_backup', 'Download Prod Backup'), ('restart_service', 'Restart Service'), ('container_shell', 'Container Shell'), ('postgres_console', 'Postgres Console'), ('host_terminal', 'Host Terminal'), ('configure_access', 'Configure Access'), ('discover_hosts', 'Discover Hosts'), ('adopt_inventory', 'Adopt Inventory'), ('add_servers', 'Add Servers')], max_length=40)),
                ("level", models.CharField(choices=[('none', 'None'), ('request', 'Request'), ('all', 'All'), ('assigned', 'Assigned'), ('assigned_nonprod', 'Assigned Nonprod'), ('assigned_readonly', 'Assigned Readonly'), ('assigned_nonprod_readonly', 'Assigned Nonprod Readonly'), ('sanitized', 'Sanitized'), ('own', 'Own')], max_length=30)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="capability_overrides", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("user", "capability"), name="personcapability_uniq")],
            },
        ),
    ]
