package discover

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"fmt"
	"math/big"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

func TestImageIdentityComesFromTheNameAndTagOnly(t *testing.T) {
	for ref, want := range map[string]string{
		"odoo-18-enterprise:latest": "18/enterprise",
		"odoo-19-combine:latest":    "19/unknown",
		"odoo:17.0":                 "17.0/unknown",
		"registry.example.test:5000/team/odoo-17-community:20260101": "17/community",
		"odoo-enterprise:19.0": "19.0/enterprise",
		"ghcr.io/acme/odoo:18.0-enterprise@sha256:" + strings.Repeat("1", 64): "18.0/enterprise",
		"odoo:latest": "unknown/unknown",
		"postgres:16": "unknown/unknown/notodoo",
	} {
		v, e, ok := imageIdentity(ref)
		got := v + "/" + e
		if !ok {
			got += "/notodoo"
		}
		if got != want {
			t.Errorf("%s: got %s, want %s", ref, got, want)
		}
	}
}

func TestReleaseVersionIsReadByRegexAndNeverRun(t *testing.T) {
	for in, want := range map[string]string{
		"version_info = (18, 0, 0, FINAL, 0, '')":                     "18.0",
		"x = 1\nversion_info = (17, 2, 0, FINAL, 0, '')\nserie = 'x'": "17.2",
		"# version_info = (1, 0)\nversion_info=(19,0,0,FINAL,0,'')":   "19.0",
		"version_info = __import__('os').system('x')":                 "",
	} {
		got, _ := releaseVersion([]byte(in))
		if got != want {
			t.Errorf("%q: got %q, want %q", in, got, want)
		}
	}
}

func TestOdooINIRules(t *testing.T) {
	o := parseOptions([]byte("[other]\ndb_user = no\n[options]\n; comment\n# comment\ndb_host = db\naddons_path = /a,\n  /b\nDB_PORT=5432\n[more]\nx=y\n"))
	same(t, "db_host", o["db_host"], "db")
	same(t, "case-insensitive key", o["db_port"], "5432")
	same(t, "other sections are ignored", o["db_user"], "")
	_, addons, _ := configFields(o)
	same(t, "a continuation line continues the value", strings.Join(addons, "|"), "/a|/b")
}

func TestNginxServerBlocks(t *testing.T) {
	conf := `
# a comment { with braces
http {
    upstream odoo { server 127.0.0.1:8069; }
    server {
        listen 80;
        listen [::]:443 ssl http2;
        server_name a.example.test "b.example.test" ~^x\d+\.example\.test$;
        ssl_certificate /etc/letsencrypt/live/a/fullchain.pem;
        ssl_certificate_key /etc/letsencrypt/live/a/privkey.pem;
        location / { proxy_pass http://odoo; }
        location /ws { proxy_pass http://127.0.0.1:8072; }
    }
}
server { listen 81; server_name c.example.test; }
`
	s := nginxServers(parseNginx([]byte(conf)))
	same(t, "two servers", len(s), 2)
	same(t, "names", csv(s[0]["server_names"]), `a.example.test,b.example.test,~^x\d+\.example\.test$`)
	same(t, "listen", csv(s[0]["listen"]), "80,[::]:443")
	same(t, "proxy_pass", csv(s[0]["proxy_pass"]), "http://odoo,http://127.0.0.1:8072")
	same(t, "the certificate, never the key", csv(s[0]["ssl_certificate"]), "/etc/letsencrypt/live/a/fullchain.pem")
	same(t, "a server outside http", csv(s[1]["server_names"]), "c.example.test")
	if got := nginxServers(parseNginx([]byte("server { server_name x; location / { proxy_pass http://y;"))); len(got) != 1 {
		t.Errorf("an unbalanced file keeps what was read: %v", got)
	}
}

func TestCaddyfileSites(t *testing.T) {
	conf := `{
    email admin@example.test
}
(common) {
    encode gzip
}
shop.example.test, www.shop.example.test {
    import common
    reverse_proxy /api/* localhost:9000
    reverse_proxy localhost:8069 {
        header_up Host {host}
    }
}
:8080 {
    respond "hi"
}
`
	s := parseCaddy([]byte(conf))
	same(t, "two sites (global options and snippets are not sites)", len(s), 2)
	same(t, "addresses", strings.Join(s[0].addresses, "|"), "shop.example.test|www.shop.example.test")
	same(t, "upstreams (a path matcher is not one)", strings.Join(s[0].upstreams, "|"), "localhost:9000|localhost:8069")
	same(t, "second site", strings.Join(s[1].addresses, "|"), ":8080")
}

func TestTraefikLabels(t *testing.T) {
	r := traefikRouters(map[string]string{
		"traefik.http.routers.a.rule":                          "Host(`a.example.test`, `b.example.test`) && PathPrefix(`/x`)",
		"traefik.http.routers.a.entrypoints":                   "web",
		"traefik.http.routers.a.service":                       "svc",
		"traefik.http.services.svc.loadbalancer.server.port":   "8069",
		"traefik.http.services.other.loadbalancer.server.port": "1",
		"traefik.http.middlewares.m.basicauth.users":           "u:hash",
	})
	same(t, "one router", len(r), 1)
	same(t, "hosts", csv(r[0]["hosts"]), "a.example.test,b.example.test")
	same(t, "the router's own service decides the port", r[0]["service_port"], "8069")
}

func TestACertificateIsReadFromItsLeaf(t *testing.T) {
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	tmpl := &x509.Certificate{SerialNumber: big.NewInt(7), Subject: pkix.Name{CommonName: "a.example.test"}, DNSNames: []string{"a.example.test", "b.example.test"},
		NotBefore: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC), NotAfter: time.Date(2027, 2, 3, 4, 5, 6, 0, time.UTC)}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	h := newHost()
	h.files["/etc/nginx/sites-enabled/a"] = "server { server_name a.example.test; ssl_certificate /etc/letsencrypt/live/a/fullchain.pem; }"
	h.files["/etc/letsencrypt/live/a/cert.pem"] = string(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}))
	c := items(t, run(t, Edge, h.env()), "certificates")[0]
	same(t, "fullchain.pem is read as the cert.pem beside it", c["referenced_by_nginx"], "/etc/letsencrypt/live/a/fullchain.pem")
	same(t, "read", c["path"], "/etc/letsencrypt/live/a/cert.pem")
	same(t, "names", csv(c["dns_names"]), "a.example.test,b.example.test")
	same(t, "expiry", c["not_after"], "2027-02-03T04:05:06Z")
}

func TestCronAndTimerEvidence(t *testing.T) {
	h := debianHost(t)
	h.files["/etc/crontab"] = "# m h dom mon dow user command\nSHELL=/bin/sh\n17 * * * * root cd / && run-parts /etc/cron.hourly\n"
	h.files["/etc/cron.d/backup"] = "0 2 * * * postgres pg_dump acme > /backup/acme.sql\n@daily odoo /usr/bin/restic backup /var/lib/odoo\nPGUSER=odoo\n"
	h.files["/etc/systemd/system/nightly.service"] = "[Service]\nExecStart=/usr/bin/pg_dump acme\n"
	h.files["/etc/systemd/system/nightly.timer"] = "x"
	out := run(t, Edge, h.env())
	jobs := items(t, out, "jobs")
	same(t, "two cron entries and one timer (the unrelated line and the assignment are skipped)", len(jobs), 3)
	same(t, "schedule", jobs[0]["schedule"], "0 2 * * *")
	same(t, "user", jobs[0]["user"], "postgres")
	same(t, "mentions", csv(jobs[0]["mentions"]), "pg_dump")
	same(t, "a keyword entry", jobs[1]["schedule"], "@daily")
	same(t, "timer", find(t, jobs, "kind", "timer")["timer"], "nightly.timer")
}

func bigHost(t *testing.T, containers int) *fakeHost {
	h := composeHost(t)
	var cs []fakeContainer
	for i := 0; i < containers; i++ {
		labels := map[string]string{}
		for j := 0; j < 12; j++ {
			labels[fmt.Sprintf("com.docker.compose.extra%02d", j)] = strings.Repeat("v", 200)
		}
		cs = append(cs, fakeContainer{id: fmt.Sprintf("%012x", i+1), project: "p", service: fmt.Sprintf("s%03d", i), image: "odoo-18-enterprise:latest",
			env: []string{"ODOO_VERSION=19.0"}, labels: labels, mounts: bind(fmt.Sprintf("/srv/p%03d/odoo.conf", i)), cmd: []string{"sleep"}})
	}
	h.setContainers(cs)
	return h
}

// D2: a result that would not fit 64 KiB is cut with its true count.
func TestAnOversizeResultIsTruncatedWithTheRightCount(t *testing.T) {
	out := run(t, Compose, bigHost(t, 300).env())
	b, _ := canonicaljson.Marshal(out)
	if len(b) > 64<<10 {
		t.Fatalf("the output is %d bytes", len(b))
	}
	list := sub(t, out, "containers")
	same(t, "count", list["count"], int64(300))
	same(t, "truncated", list["truncated"], true)
	if n := len(list["items"].([]any)); n == 0 || n >= 128 {
		t.Errorf("%d items kept", n)
	}
}

func TestAShortResultIsNotTruncated(t *testing.T) {
	list := sub(t, run(t, Compose, bigHost(t, 3).env()), "containers")
	same(t, "count", list["count"], int64(3))
	same(t, "truncated", list["truncated"], false)
}

func TestUnitsBeyondTheCapKeepTheirCount(t *testing.T) {
	h := newHost()
	for i := 0; i < 100; i++ {
		h.addUnit(fmt.Sprintf("odoo-%03d.service", i), "odoo", int64(3000+i), "/bin/odoo\x00-c\x00/etc/odoo/x.conf\x00")
	}
	units := sub(t, run(t, Systemd, h.env()), "units")
	same(t, "count", units["count"], int64(100))
	same(t, "truncated", units["truncated"], true)
	same(t, "kept", len(units["items"].([]any)), maxUnits)
}

func TestHugeDirectoryListingsKeepTheHelpersCountNotTheirLength(t *testing.T) {
	h := debianHost(t)
	h.big = 4100 // every listable directory now has 4100 more entries than it shows
	out := run(t, OdooFiles, h.env())
	cfg := items(t, out, "configs")[0]
	for _, a := range items(t, cfg, "addons") {
		if a["status"] == StatusOK {
			same(t, "listing_truncated", a["listing_truncated"], true)
		}
	}
}

func TestEveryProbeKeepsAKnownStatus(t *testing.T) {
	for _, f := range []func(context.Context, Env) (M, error){Systemd, Compose, OdooFiles, Edge} {
		for name, p := range sub(t, run(t, f, debianHost(t).env()), "probes") {
			switch p.(M)["status"] {
			case StatusOK, StatusDenied, StatusUnsupported, StatusError:
			default:
				t.Errorf("%s: %v", name, p)
			}
		}
	}
	_ = helper.CodeRefused
}

// Only not_found is absent. A refusal is a denial even for a default path: a host installed before
// M03 keeps its old helper.toml, and must be told which pattern to add (Opus review of C2).
func TestOnlyNotFoundMeansAbsent(t *testing.T) {
	refusal := &helper.Error{Code: helper.CodeRefused}
	same(t, "a refused default path is a denial", isAbsent(refusal, "/etc/caddy/Caddyfile"), false)
	same(t, "a refused default directory is a denial", isDirAbsent(refusal, "/etc/nginx/conf.d"), false)
	same(t, "a custom path is a denial", isAbsent(refusal, "/opt/shop/odoo.conf"), false)
	same(t, "not_found is absent", isAbsent(&helper.Error{Code: helper.CodeNotFound}, "/opt/shop/odoo.conf"), true)
	same(t, "another error is not", isAbsent(&helper.Error{Code: helper.CodeTooLarge}, "/etc/crontab"), false)
}
