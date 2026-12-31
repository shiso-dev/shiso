package jobs

import (
	"slices"
	"testing"
)

// A look says how many things beyond the environment its code reaches, without a name.
func TestALookCountsTheOthers(t *testing.T) {
	w := readyWorld(t)
	if r := w.looks(deploys()); !slices.Equal(r["others"], []string{"0"}) {
		t.Errorf("alone: %v", r)
	}
	w.write("/etc/odoo/b.conf", "[options]\ndb_user = b\ndb_name = b\n")
	w.service("b.service", "other", "/usr/bin/odoo")
	if r := w.looks(deploys()); !slices.Equal(r["others"], []string{"1"}) {
		t.Errorf("another one: %v", r)
	}
	if r := w.looks(noDeploys()); len(r["others"]) != 0 {
		t.Errorf("taking away looks at nobody: %v", r)
	}
}
