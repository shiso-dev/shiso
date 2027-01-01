//go:build realhost

package jobs

// Root's functions and the real body together on a real PostgreSQL: what root writes into update.json is what the
// body gets, and root's look at the catalogue is answered by the server. scripts/acceptance/database_copy.sh runs
// these.

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"
)

// together is root with its stand-ins for the machine, on the databases of a real server.
func together(t *testing.T) (*copying, *copyServer) {
	t.Helper()
	p := newCopyServer(t, "crm", "prod")
	c := newCopying(t)
	c.l.Databases, c.l.Role = p.l.Databases, "client"
	run := c.s.run
	c.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
		if program == "psql" && strings.Contains(args[len(args)-1], "pg_shdepend") {
			c.there = map[string]aDatabase{}
			var all [][3]any
			text := p.sql("postgres", "SELECT json_agg(json_build_array(datname, pg_get_userbyid(datdba), datallowconn AND datconnlimit <> -2)) FROM pg_database")
			if err := json.Unmarshal([]byte(text), &all); err != nil {
				t.Fatal(err)
			}
			for _, d := range all {
				owner := d[1].(string)
				if owner == "client" {
					owner = "odoo" // what the stand-in catalogue calls the role
				}
				c.there[d[0].(string)] = aDatabase{owner, d[2].(bool)}
			}
		}
		return run(ctx, uid, program, args...)
	}
	c.unit = func(copyJob) string {
		folder := t.TempDir()
		if err := os.WriteFile(folder+"/job", []byte(c.read(copyOrder41)), 0o400); err != nil {
			t.Fatal(err)
		}
		t.Setenv("CREDENTIALS_DIRECTORY", folder)
		var out bytes.Buffer
		p.s.runTryCopy([]string{"--environment", "41", "--name", "acme-prod", "--python", p.shim + "/python3", "--odoo", p.shim + "/odoo-bin"}, &out)
		return out.String()
	}
	return c, p
}

func updated(p *copyServer) {
	for _, name := range p.l.Databases {
		p.sql(name, "UPDATE marker SET v = 'updated'")
	}
}

func wantOriginal(t *testing.T, p *copyServer) {
	t.Helper()
	for _, name := range p.l.Databases {
		if got := p.marker(name); got != name {
			t.Errorf("%s holds %q", name, got)
		}
	}
}

func TestCopyPGRootAndTheBodyKeepTheOldDatabaseUntilTheMarkIsWritten(t *testing.T) {
	c, p := together(t)
	if word, database := c.copy(context.Background()); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	updated(p)
	unit := c.unit
	c.unit = func(job copyJob) string { unit(job); panic("cut") } // between the body and root's mark
	cut(func() { c.putBack() })
	c.unit = unit
	left := p.ours()
	if word, _ := c.drop(); word != "database_unclear" || p.ours() != left || left != p.oldName(0)+" "+p.oldName(1) {
		t.Fatalf("%q, there was %q, there is %q", word, left, p.ours())
	}
	free := c.blocked()
	if word, _ := c.putBack(); word == "" || p.ours() != left {
		t.Fatalf("%q, %q", word, p.ours())
	}
	free()
	if word, database := c.putBack(); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	wantOriginal(t, p)
	if word, database := c.drop(); word != "" || p.ours() != "" || c.read(copies41) != "" {
		t.Errorf("%q %q, left %q", word, database, p.ours())
	}
	wantOriginal(t, p)
	p.neverOpen()
}

func TestCopyPGForAServerElsewhereALostCopyIsNotMarked(t *testing.T) {
	c, p := together(t)
	c.l.Socket = "db.example.com"
	if word, database := c.copy(context.Background()); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	updated(p)
	p.sql("postgres", "DROP DATABASE "+quoted(p.copyName(1)))
	if word, database := c.putBack(); word != "database_unclear" || database != "prod" || c.marked() != 0 {
		t.Errorf("%q %q, %d marks", word, database, c.marked())
	}
}
