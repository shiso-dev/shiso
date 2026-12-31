"""The permission keys code compares with that `agents_permissions.xml` declares; checked in
`AgentsConfig.ready` against the records.

Fleet declares the keys of what it reads on a host (scans, logs, adding servers). The modules
above it, such as discovery and monitoring, import them from here.
"""

ADD_SERVERS = "add_servers"
DISCOVER_HOSTS = "discover_hosts"
VIEW_LOGS = "view_logs"
MANAGE_SERVERS = "manage_servers"
# About a server as a whole: whoever holds one at "all" holds it for every server.
SERVER_WIDE = frozenset({MANAGE_SERVERS})
