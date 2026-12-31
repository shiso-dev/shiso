//go:build realodoo

package deploy

// `job run facts` in the image of a real Odoo with a PostgreSQL: see scripts/acceptance/backup_capture.sh. The
// container cannot write, as the facts job's unit cannot, but for /tmp.

import (
	"bytes"
	"cmp"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestOdooFacts(t *testing.T) {
	const data = "/opt/facts-data" // not there, and nobody can make it: Odoo may try to make addons/<series> in it
	requests := "/tmp/requests"
	if err := os.MkdirAll(requests, 0o700); err != nil {
		t.Fatal(err)
	}
	ask := func(question string) Result {
		if err := os.WriteFile(requests+"/"+RequestFile, []byte(NewFacts(id, question, "")), 0o600); err != nil {
			t.Fatal(err)
		}
		folder, err := os.OpenRoot(requests)
		if err != nil {
			t.Fatal(err)
		}
		defer folder.Close()
		var out bytes.Buffer
		f := Facts{Environment: 41, Databases: []string{"capture"}, Conf: os.Getenv("FACTS_CONF"), Socket: "/run/postgresql", Port: 5432, Role: "odoo",
			Python: "python3", Odoo: "/usr/bin/odoo", DataDir: data, Request: folder, Limit: 45 * time.Second, Out: &out}
		if address := os.Getenv("FACTS_ADDRESS"); address != "" { // a server elsewhere, under the name of odoo.conf
			f.Socket, f.Addresses = "db.invalid", []string{address}
		}
		code := f.Run()
		r, ended, err := gather(strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n"))
		if code != 0 || !ended || err != nil || !slices.Equal(r["result"], []string{"facts"}) {
			t.Fatalf("%d %v %v: %s", code, ended, err, out.String())
		}
		t.Log(question, r["version"], r["may_copy"], r["folders"], len(r["modules"]), "modules on the first page")
		return r
	}
	version, mayCopy := os.Getenv("FACTS_VERSION"), cmp.Or(os.Getenv("FACTS_MAY_COPY"), "yes")
	r := ask(Modules)
	if !strings.HasPrefix(r["version"][0], version) || !slices.Equal(r["may_copy"], []string{mayCopy}) ||
		!slices.ContainsFunc(r["modules"], func(m string) bool {
			f := strings.Split(m, ",")
			return len(f) == 4 && f[0] == "capture/base" && f[1] == "installed" && strings.HasPrefix(f[2], version) && f[3] != ""
		}) {
		t.Errorf("%v", r)
	}
	if own := ask(OwnModules); !slices.Contains(own["modules"], "base") {
		t.Errorf("%v", own["modules"])
	}
	if _, err := os.Stat(data); !os.IsNotExist(err) {
		t.Error("something was written:", err)
	}
}
