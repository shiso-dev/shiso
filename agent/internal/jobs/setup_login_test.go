package jobs

import (
	"strings"
	"testing"
)

// hbaRule is one line of pg_hba.conf as PostgreSQL shows it.
func hbaRule(kind, database, user, method, options string) string {
	return `{"type":"` + kind + `","database":["` + database + `"],"user_name":["` + user + `"],"auth_method":"` + method + `","options":` + options + `,"error":null}`
}

// The lines for pg_ident.conf and pg_hba.conf are printed only when the login of the job is missing.
func TestLoginLinesOnlyForAMissingLogin(t *testing.T) {
	const named = `[{"map_name":"m","sys_name":"odoo","pg_username":"acme","error":null,"file_name":"/etc/pg/pg_ident.conf"}]`
	mapped := hbaRule("local", "prod", "acme", "peer", `["map=m"]`)
	password := hbaRule("local", "all", "all", "scram-sha-256", "null")
	for name, c := range map[string]struct {
		role    string
		rules   []string
		missing bool
	}{
		"peer for the same name":               {"odoo", []string{peerForAll}, false},
		"a map for the other name":             {"acme", []string{mapped, peerForAll}, false},
		"trust on the socket":                  {"acme", []string{hbaRule("local", "all", "all", "trust", "null")}, false},
		"no map for the other name":            {"acme", []string{peerForAll}, true},
		"a password":                           {"odoo", []string{password}, true},
		"a line with a mistake":                {"odoo", []string{peerForAll, `{"error":"invalid authentication method"}`}, true},
		"trust over the network only":          {"odoo", []string{hbaRule("host", "all", "all", "trust", "null"), password}, true},
		"a password before peer":               {"odoo", []string{hbaRule("local", "prod", "all", "md5", "null"), peerForAll}, true},
		"peer for another database only":       {"odoo", []string{hbaRule("local", "else", "all", "peer", "null"), password}, true},
		"a regular expression before the rule": {"odoo", []string{hbaRule("local", "/^pr", "all", "md5", "null"), peerForAll}, true},
	} {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_user = "+c.role+"\n")
			w.maps = named
			w.rules(c.rules...)
			if r := w.looks(backupOf("prod")); result(r) != "ready" {
				t.Fatal(result(r))
			}
			if got := strings.Contains(w.read(lastText), "pg_hba.conf, above"); got != c.missing {
				t.Errorf("printed %v, want %v", got, c.missing)
			}
		})
	}
}
