package jobs

// A copy of a database belongs to Odoo's role like the database itself. The look at the rules leaves out the names
// that copies.json of the environment holds, and no others: else every order after a kept copy ends server_changed.

import (
	"context"
	"slices"
	"strings"
	"testing"
)

const copies41 = "/var/lib/shiso-deploy/41/copies.json"

func copiesRecord(databases ...string) string {
	var all []string
	for i, name := range databases {
		n := string(rune('0' + i))
		all = append(all, `{"name":"`+name+`","copy":"shiso-copy-e41-`+n+`","old":"shiso-old-e41-`+n+`"}`)
	}
	return `{"version":1,"order":"` + strings.Repeat("a", 64) + `","databases":[` + strings.Join(all, ",") + `]}` + "\n"
}

// roleOwns is PostgreSQL's answer about the role: these databases are its own, and one is somebody else's.
func roleOwns(names ...string) string {
	all := []string{`["else",false,false,false,"other"]`}
	for _, name := range names {
		all = append(all, `["`+name+`",true,true,false,"odoo"]`)
	}
	return `{"found":true,"strong":false,"databases":[` + strings.Join(all, ",") + `]}`
}

// judged is what the look finds: the databases that Odoo serves, and everything it reaches beside them.
func (w *world) judged() string {
	w.t.Helper()
	l := w.list()
	l.Databases = nil
	shared, err := w.s.judge(context.Background(), &l)
	said := strings.Join(l.Databases, ",") + "\n"
	for _, r := range shared {
		said += r.text + "\n"
	}
	if err != nil {
		said += err.Error()
	}
	return said
}

func TestTheLookLeavesOutTheCopiesThatAreWrittenDown(t *testing.T) {
	for _, named := range []bool{true, false} {
		w := allowedWorld(t)
		if !named { // Odoo serves every database of its role
			w.write("/etc/odoo/odoo.conf", strings.Replace(w.read("/etc/odoo/odoo.conf"), "db_name = prod\n", "", 1))
		}
		w.pg = roleOwns("prod")
		before := w.judged()
		w.pg = roleOwns("prod", "shiso-copy-e41-0", "shiso-old-e41-0")
		unrecorded := w.judged()
		if !strings.Contains(unrecorded, "shiso-copy-e41-0") {
			t.Fatalf("db_name %v: a database that no record names must be judged:\n%s", named, unrecorded)
		}
		w.write(copies41, copiesRecord("prod"))
		if after := w.judged(); after != before {
			t.Errorf("db_name %v: with copies.json the copies must be left out; got\n%s\nwant\n%s", named, after, before)
		}
		// Only the names it holds: another copy-like name stays.
		w.pg = roleOwns("prod", "shiso-copy-e41-0", "shiso-copy-e41-7")
		if said := w.judged(); strings.Contains(said, "shiso-copy-e41-0") || !strings.Contains(said, "shiso-copy-e41-7") {
			t.Errorf("db_name %v: only the written names go:\n%s", named, said)
		}
	}
}

// The database itself is not a copy, whatever the record says of it, and a record that cannot be read hides nothing.
func TestOnlyTheCopyNamesOfThisEnvironmentsRecordAreLeftOut(t *testing.T) {
	w := allowedWorld(t)
	w.pg = roleOwns("prod", "shiso-copy-e41-0")
	w.write(copies41, copiesRecord("prod"))
	if said := w.judged(); strings.Contains(said, "shiso-copy-e41-0") || !strings.HasPrefix(said, "prod\n") {
		t.Fatalf("the copy goes, the database stays:\n%s", said)
	}
	for what, record := range map[string]string{
		"not JSON":            "shiso-copy-e41-0\n",
		"an unknown version":  strings.Replace(copiesRecord("prod"), `"version":1`, `"version":2`, 1),
		"an unknown field":    strings.Replace(copiesRecord("prod"), `"version":1`, `"version":1,"more":1`, 1),
		"cut off in the file": copiesRecord("prod")[:80],
	} {
		w.write(copies41, record)
		if said := w.judged(); !strings.Contains(said, "shiso-copy-e41-0") {
			t.Errorf("%s: a record that cannot be read hides a database:\n%s", what, said)
		}
	}
	w.write(copies41, strings.Replace(copiesRecord("prod"), "shiso-copy-e41-0", "else", 1))
	w.pg = strings.Replace(roleOwns("prod", "shiso-copy-e41-0"), `["else",false,false,false,"other"]`, `["else",true,true,false,"odoo"]`, 1)
	if said := w.judged(); !strings.Contains(said, "else") {
		t.Errorf("a record that names a client's database as a copy hides it:\n%s", said)
	}
	w.pg = roleOwns("prod", "shiso-copy-e41-0")
	w.write(copies41, "")
	w.write("/var/lib/shiso-deploy/42/copies.json", copiesRecord("prod"))
	if said := w.judged(); !strings.Contains(said, "shiso-copy-e41-0") {
		t.Errorf("the record of another environment hides a database:\n%s", said)
	}
}

// Without db_name Odoo serves every database of its role: a copy would join the list, and the order would count as
// one for a server that changed.
func TestAKeptCopyDoesNotRefuseTheNextOrder(t *testing.T) {
	d := deployable(t)
	d.write(odooConf, strings.Replace(d.read(odooConf), "db_name = prod\n", "", 1))
	d.pg = roleOwns("prod", "shiso-copy-e41-0")
	d.write(copies41, copiesRecord("prod"))
	if said := d.runs(d.order()); slices.Contains([]string{"refused:server_changed", "refused:cannot_judge"}, said) {
		t.Errorf("with a written copy the order says %q", said)
	}
}
