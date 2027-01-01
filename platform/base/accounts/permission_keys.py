"""The permission keys code compares with that `accounts_permissions.xml` declares.

The permission records stay the only list (decision 0167). `AccountsConfig.ready` checks these
against them, so a renamed or removed record stops start-up instead of failing at a check.
A module that declares its own permission keeps its constant in its own package.
"""

VIEW_INVENTORY = "view_inventory"
ADD_CLIENTS = "add_clients"
APPROVE_PROD_CHANGE = "approve_prod_change"
OVERWRITE_PROD = "overwrite_prod"
RESTART_SERVICE = "restart_service"
MANAGE_CONNECTIONS = "manage_connections"
DEPLOY_NONPROD = "deploy_nonprod"
INITIATE_PROD_DEPLOY = "initiate_prod_deploy"
