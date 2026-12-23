package discover

import "testing"

// A backup job for a client called "odoo-prod" is not an Odoo service: found as one, it would be
// offered for adoption, and its journal as a log of that client.
func TestSystemdDoesNotListSHISOsOwnJobs(t *testing.T) {
	h := newHost()
	h.addUnit("odoo-prod.service", "odoo", 4001, "/usr/bin/python3\x00/opt/odoo/odoo-bin\x00-c\x00/etc/odoo.conf\x00")
	h.addUnit("shiso-job-backup-odoo-prod.service", "odoo", 4002, "/usr/local/bin/shiso-agent\x00job\x00run\x00backup\x00")
	units := items(t, run(t, Systemd, h.env()), "units")
	same(t, "one Odoo service", len(units), 1)
	same(t, "which is the real one", units[0]["unit"], "odoo-prod.service")
}
