package discover

import (
	"context"
	"fmt"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// The planted secret is in F1's, F2's, F5's, F6's and F3's configuration, F2's command line, the
// container environments, a Traefik basic-auth label and a cron line. It must reach no output of any
// of the four observations, on any fixture host, and no error text.
func TestThePlantedSecretReachesNoOutput(t *testing.T) {
	cron := "MAILTO=root\nPGPASSWORD=" + secret + "\n0 2 * * * odoo PGPASSWORD=" + secret + " pg_dump -h db --password=" + secret + " acme > /backup/x.sql\n" +
		"30 3 * * * root restic -r rest:https://u:" + secret + "@backup.example.test/r backup /var/lib/odoo --password-file /root/pw\n"
	timer := "[Service]\nExecStart=/usr/bin/restic backup /var/lib/odoo --password " + secret + "\n"
	hosts := map[string]*fakeHost{"debian": debianHost(t), "ubuntu": ubuntuHost(t), "compose": composeHost(t)}
	for _, h := range hosts {
		h.files["/etc/crontab"] = ""
		h.files["/etc/cron.d/odoo-backup"] = cron
		h.files["/etc/systemd/system/odoo-backup.service"] = timer
		h.files["/etc/systemd/system/odoo-backup.timer"] = "[Timer]\nOnCalendar=daily\n"
		h.files["/etc/caddy/Caddyfile"] = "shop.example.test {\n  reverse_proxy localhost:8069\n  basicauth { admin " + secret + " }\n}\n"
	}
	control := false
	for name, h := range hosts {
		for _, f := range h.files {
			control = control || strings.Contains(f, secret)
		}
		for _, p := range h.procs {
			control = control || strings.Contains(p, secret)
		}
		for _, d := range h.docker {
			control = control || strings.Contains(d, secret)
		}
		for task, f := range map[string]func(context.Context, Env) (M, error){"systemd": Systemd, "compose": Compose, "odoo_files": OdooFiles, "edge": Edge} {
			out, err := f(context.Background(), h.env())
			if err != nil {
				t.Fatalf("%s/%s: %v", name, task, err)
			}
			b, _ := canonicaljson.Marshal(out)
			if strings.Contains(string(b), secret) {
				t.Errorf("%s/%s: the planted secret is in the output", name, task)
			}
			if strings.Contains(string(b), "PASSWORD") && !strings.Contains(string(b), `"DB_PASSWORD":{"present":true}`) && name == "compose" && task == "compose" {
				t.Errorf("compose: a password variable is reported some other way: %s", b)
			}
		}
	}
	if !control {
		t.Fatal("the secret is not in any fake input: the test would prove nothing")
	}
}

func TestSecretBearingNamesAreReportedAsPresentOnly(t *testing.T) {
	_, _, secrets := configFields(ParseOptions([]byte("[options]\nadmin_passwd = " + secret + "\ndb_password = " + secret + "\nsmtp_password =\napi_key = " + secret + "\ndb_user = odoo\n")))
	same(t, "secrets", fmt.Sprint(secrets), "map[admin_passwd:map[present:true] api_key:map[present:true] db_password:map[present:true] smtp_password:map[present:false]]")
	fields, _, _ := configFields(ParseOptions([]byte("[options]\nadmin_passwd = x\ndb_user = odoo\nunknown_option = " + secret + "\n")))
	same(t, "only allow-listed fields leave", fmt.Sprint(fields), "map[db_user:odoo]")
}

func TestDescribeArgvDropsEveryOptionValue(t *testing.T) {
	argv := []string{"/usr/bin/python3", "/opt/odoo/odoo-bin", "-c", "/etc/odoo.conf", "--db_password=" + secret, "--admin-passwd", secret, "-d", "mydb", "-pSECRETSTUFF", "--http-port=8069", "positional-" + secret}
	got := fmt.Sprint(describeArgv(argv))
	if strings.Contains(got, secret) || strings.Contains(got, "SECRETSTUFF") || strings.Contains(got, "mydb") || strings.Contains(got, "8069") {
		t.Errorf("a value leaked: %s", got)
	}
	for _, want := range []string{"config_path:/etc/odoo.conf", "argv0:/usr/bin/python3", "db_password:map[present:true]", "admin-passwd:map[present:true]", "http-port"} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q in %s", want, got)
		}
	}
}

func TestDescribeArgvNamesAnOptionWithItsValueStuckToIt(t *testing.T) {
	got := describeArgv([]string{"/usr/bin/odoo", "-dacme", "-r" + secret, "-D/srv/data", "-d", "acme", "-p" + secret})
	same(t, "options", fmt.Sprint(got["option_names"]), "[d r D]")
	if s := fmt.Sprint(got); strings.Contains(s, secret) || strings.Contains(s, "acme") || strings.Contains(s, "/srv/data") {
		t.Errorf("a value leaked: %s", s)
	}
}

func TestCommandShapeKeepsNoValue(t *testing.T) {
	for _, in := range []string{
		"PGPASSWORD=" + secret + " pg_dump acme",
		`RESTIC_PASSWORD="` + secret + `" restic backup`,
		"pg_dump --password=" + secret + " acme",
		"restic --password " + secret + " backup",
		"restic -r rest:https://user:" + secret + "@host/repo backup",
		"curl --token '" + secret + "' x",
		"odoo-bin -d acme -w " + secret + " --stop-after-init", // Odoo's short db_password option
		"mysqldump -u root -p" + secret + " acme",
		"curl -u admin:" + secret + " https://x",
	} {
		if out := commandShape(in); strings.Contains(out, secret) {
			t.Errorf("a value leaked: %q -> %q", in, out)
		}
	}
	if got := commandShape("PGPASSWORD=x pg_dump -h db -U odoo --format=c acme | gzip > /backup/a.gz"); got != "pg_dump -h -U --format | gzip" {
		t.Errorf("shape %q", got)
	}
}

// An error carries a fixed reason, never a helper message or content.
func TestAnErrorKeepsOnlyTheHelperCode(t *testing.T) {
	o := classify(&helper.Error{Code: helper.CodeTooLarge, Message: "contains " + secret}, "/x", kindFile)
	if strings.Contains(fmt.Sprint(o), secret) || o.status != StatusError || o.detail != helper.CodeTooLarge {
		t.Errorf("outcome %+v", o)
	}
}
