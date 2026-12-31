package jobs

import (
	"regexp"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

func good() backupUnit {
	return backupUnit{Name: "acme-prod", Service: "odoo-17.service", Database: "prod", Role: "odoo", Socket: "/run/postgresql", Port: 5432,
		User: "odoo", Conf: "/etc/odoo/odoo.conf", FilesRoot: "/var/lib/odoo", Filestore: ".local/share/Odoo/filestore",
		Folder: "/var/backups/shiso/acme-prod"}
}

// Everything that gets into a unit file: a value that could end a line, add an option, be expanded by
// systemd or leave its folder is refused, whatever it came from.
func TestValuesOfTheUnitAreChecked(t *testing.T) {
	if err := good().check(); err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(*backupUnit, string){
		"name":     func(u *backupUnit, s string) { u.Name = s },
		"service":  func(u *backupUnit, s string) { u.Service = s },
		"database": func(u *backupUnit, s string) { u.Database = s },
		"role":     func(u *backupUnit, s string) { u.Role = s },
		"user":     func(u *backupUnit, s string) { u.User = s },
		"socket":   func(u *backupUnit, s string) { u.Socket = s },
		"conf":     func(u *backupUnit, s string) { u.Conf = s },
		"files":    func(u *backupUnit, s string) { u.FilesRoot = s },
		"below":    func(u *backupUnit, s string) { u.Filestore = s },
		"folder":   func(u *backupUnit, s string) { u.Folder = s },
	} {
		for _, bad := range []string{"", "a b", "/a b", "/a\nUser=root", "/a%h", "/a$HOME", `/a\x`, `/a"b`, "/a'b", "/a:b", "/a,b", "/a/../b", "..", "/a/", "/a//b",
			"--help", "/a\tb", "/a\x00b", "/", "../x", "/-x\x7f"} {
			u := good()
			change(&u, bad)
			if u.check() == nil {
				t.Errorf("%s %q was accepted", name, bad)
			}
		}
	}
	for _, name := range []string{"Acme", "-acme", "acme_prod", "acme.prod", strings.Repeat("a", 41)} {
		u := good()
		u.Name = name
		if u.check() == nil {
			t.Errorf("name %q was accepted", name)
		}
	}
}

// Every unit SHISO's agent can make: one form, a kind without a hyphen (or two jobs could share a name),
// and never a section that starts it by itself, but for the deploy: it repairs what a power cut left.
func TestTheUnitsOfEveryTemplate(t *testing.T) {
	name := regexp.MustCompile(`^shiso-(job-(` + strings.Join(kinds, "|") + `)-[a-z0-9][a-z0-9-]*|copy-[a-z0-9-]+)$`)
	deploy := List{Name: "acme-prod", Environment: 41, Service: "systemd:odoo-17.service"}
	restore := restoreUnit{Name: "acme", Environment: "41", Service: "odoo-17.service"}
	send := transferJob{environment: "41", agentName: "shiso-agent", backups: []string{"/var/backups/shiso/e41-d7"}}
	texts := map[string]string{good().unit(): good().render(), deploy.unitName(): deploy.render("/etc/odoo"), restore.unit(): restore.render(), send.name(): send.render(),
		fetchName(41): fetchText(deploy, "shiso-agent"), placeName(41): placeText(41, "1001")}
	if len(texts) != len(kinds) {
		t.Fatalf("%d kinds, %d templates tested", len(kinds), len(texts))
	}
	for unit, text := range texts {
		if !name.MatchString(unit) || !helper.IsJobUnit(unit) {
			t.Errorf("unit name %s", unit)
		}
		if strings.Contains(text, "[Install]") != (unit == deploy.unitName()) || strings.Contains(text, "{{") || strings.Contains(text, "<no value>") {
			t.Errorf("%s:\n%s", unit, text)
		}
	}
	for _, line := range []string{
		"Description=SHISO backup of odoo-17.service: database prod",
		"User=odoo",
		"ExecStart=/usr/local/bin/shiso-agent job run backup --database prod --filestore .local/share/Odoo/filestore --socket /run/postgresql --port 5432 --role odoo",
		"BindReadOnlyPaths=/var/lib/odoo:/run/shiso-job/data",
		"BindReadOnlyPaths=/var/lib/shiso-jobs/shiso-job-backup-acme-prod:/run/shiso-job/request",
		"BindPaths=/var/backups/shiso/acme-prod:/run/shiso-job/folder",
		"InaccessiblePaths=-/srv -/mnt -/media -/etc/odoo/odoo.conf",
		"Environment=SHISO_JOB_TEMPLATE=1", "UMask=0007", "PrivateNetwork=yes", "RuntimeMaxSec=6h5min",
		"MemoryMax=2G", "MemorySwapMax=0", "OOMPolicy=stop", "OOMScoreAdjust=500", "TasksMax=64",
	} {
		if !strings.Contains(good().render(), "\n"+line+"\n") {
			t.Errorf("missing: %s", line)
		}
	}
}

// Odoo's own order: the command line wins over the file, "False" and nothing mean the default.
// A role can have the name of something that pg_ident.conf or pg_hba.conf reads as more than one role. In quotes
// it is only a name; what quotes would not hold does not get as far as the hint.
func TestTheHintLetsTheUserInAsOneRole(t *testing.T) {
	for _, role := range []string{"all", "samerole", "samegroup", "sameuser", "replication", "ALL", "erp"} {
		u := good()
		u.Role = role
		if err := u.check(); err != nil {
			t.Errorf("%s: %v", role, err)
		}
		hint, n := u.loginHint(), 0
		for _, line := range strings.Split(hint, "\n") {
			if f := strings.Fields(line); strings.HasPrefix(line, "  to pg_") {
				n++
				if strings.Count(line, `"`+role+`"`) != 1 || slices.Contains(f, role) {
					t.Errorf("%s: %s", role, line)
				}
			}
		}
		if n != 2 {
			t.Errorf("%s: %s", role, hint)
		}
	}
	for _, role := range []string{"+erp", "/erp", "/^.*$", "@erp", "erp,postgres", "erp postgres", `erp"`, `erp" "postgres`, "erp\npostgres", "erp#", "", `\1`} {
		u := good()
		u.Role = role
		if u.check() == nil {
			t.Errorf("%q was accepted", role)
		}
	}
}

func TestSettingsOfTheRunningOdoo(t *testing.T) {
	conf := "[options]\ndata_dir = /srv/odoo\ndb_host = False\ndb_port = False\ndb_user = erp\n"
	for _, c := range []struct {
		argv, conf, want string
	}{
		{"python3 odoo-bin -c /etc/odoo.conf", conf, "/srv/odoo /run/postgresql 5432 erp"},
		{"python3 odoo-bin --config=/etc/odoo.conf --data-dir /data --db_host=/tmp -r x --db_port 5433", conf, "/data /tmp 5433 x"},
		{"python3 odoo-bin -c /etc/odoo.conf -D /data --db_user=y", conf, "/data /run/postgresql 5432 y"},
		{"odoo -c /etc/odoo.conf", "[options]\ndb_host = localhost\n", "/home/deploy/.local/share/Odoo /run/postgresql 5432 odoo"},
		{"odoo -c /etc/odoo.conf", "[options]\ndb_host = db.example.com\n", "error"},
		{"odoo -c /etc/odoo.conf --db_port=x", conf, "error"},
		{"odoo -c /etc/odoo.conf --db_user postgres", conf, "error"},
		{"odoo -c /etc/odoo.conf -D /data", "[options]\ndb_host = false\ndb_port = false\ndb_user = false\ndb_name = false\n", "/data /run/postgresql 5432 odoo"},
		// Odoo's parser completes a shortened option.
		{"odoo -c /etc/odoo.conf --db_us=x", conf, "error"},
		{"odoo -c /etc/odoo.conf --db_us x", conf, "error"},
		{"odoo -c /etc/odoo.conf --db_h=/tmp", conf, "error"},
		{"odoo -c /etc/odoo.conf --db_p 5433", conf, "error"},
		{"odoo -c /etc/odoo.conf --datab=x", conf, "error"},
		{"odoo -c /etc/odoo.conf --data-d=/x", conf, "error"},
		{"odoo -c /etc/odoo.conf --conf=/etc/other.conf", conf, "error"},
		{"odoo -c /etc/odoo.conf --db_maxconn=8 --db-filter=x --http-port 1", conf, "/srv/odoo /run/postgresql 5432 erp"},
	} {
		s, err := settings(strings.Fields(c.argv), []byte(c.conf), "odoo", "/home/deploy/.local/share/Odoo")
		got := "error"
		if err == nil {
			got = s.String()
		}
		if got != c.want {
			t.Errorf("%s with %q: %s (%v), want %s", c.argv, c.conf, got, err, c.want)
		}
	}
	for argv, want := range map[string]string{"odoo -c /a.conf": "/a.conf", "odoo --config /a.conf": "/a.conf", "odoo --config=/a.conf": "/a.conf", "odoo -c/a.conf": "/a.conf", "odoo -d x": "", "odoo -c a.conf": ""} {
		if got := configPath(strings.Fields(argv)); got != want {
			t.Errorf("%s: %q", argv, got)
		}
	}
}
