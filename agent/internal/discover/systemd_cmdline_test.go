package discover

import "testing"

// A unit whose name does not say odoo is still an Odoo service when its main process runs
// odoo-bin (OPS-14); the command line is already read for the named units.
func TestSystemdFindsAnOdooServiceByItsCommandLineNotOnlyByItsName(t *testing.T) {
	h := newHost()
	h.addUnit("shop.service", "shop", 4001, "/usr/bin/python3\x00/opt/shop/odoo-bin\x00-c\x00/etc/shop.conf\x00")
	h.addUnit("erp-web.service", "erp", 4002, "/opt/erp/venv/bin/python\x00/opt/erp/src/odoo-bin\x00--config=/etc/erp.conf\x00")
	h.addUnit("nginx.service", "www-data", 4003, "nginx: master process /usr/sbin/nginx\x00")
	h.addUnit("odoo-named.service", "odoo", 4004, "/usr/bin/python3\x00/opt/odoo/odoo-bin\x00-c\x00/etc/odoo.conf\x00")
	units := items(t, run(t, Systemd, h.env()), "units")
	same(t, "only the three Odoo units are listed", len(units), 3)
	for _, name := range []string{"shop.service", "erp-web.service", "odoo-named.service"} {
		same(t, name+" process_status", find(t, units, "unit", name)["process_status"], StatusOK)
	}
	for _, u := range units {
		if u["unit"] == "nginx.service" {
			t.Fatal("nginx.service has no odoo in its name or command line and must not be listed")
		}
	}
}
