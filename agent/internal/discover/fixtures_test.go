package discover

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// expected loads the C1 contract of one fixture in stub mode.
func expected(t *testing.T, id string) M {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(fixtures, "expected", "stub", id+".json"))
	if err != nil {
		t.Fatal(err)
	}
	var m M
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatal(err)
	}
	return m
}

func sub(t *testing.T, m M, keys ...string) M {
	t.Helper()
	for _, k := range keys {
		next, ok := m[k].(map[string]any)
		if !ok {
			t.Fatalf("no object %q in %v", k, m)
		}
		m = next
	}
	return m
}

func run(t *testing.T, f func(context.Context, Env) (M, error), env Env) M {
	t.Helper()
	out, err := f(context.Background(), env)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := canonicaljson.Marshal(out); err != nil {
		t.Fatalf("the output is not canonical JSON: %v", err)
	}
	return out
}

func items(t *testing.T, m M, key string) []M {
	t.Helper()
	var out []M
	for _, it := range sub(t, m, key)["items"].([]any) {
		out = append(out, it.(M))
	}
	return out
}

func find(t *testing.T, list []M, key, value string) M {
	t.Helper()
	for _, e := range list {
		if e[key] == value {
			return e
		}
	}
	t.Fatalf("no entry with %s=%s in %d entries", key, value, len(list))
	return nil
}

func same(t *testing.T, what string, got any, want any) {
	t.Helper()
	if fmt.Sprint(got) != fmt.Sprint(want) {
		t.Errorf("%s: got %v, want %v", what, got, want)
	}
}

func csv(v any) string {
	var parts []string
	for _, x := range v.([]any) {
		parts = append(parts, x.(string))
	}
	return strings.Join(parts, ",")
}

func TestSystemdReportsF1AndF2LikeTheFixtureSays(t *testing.T) {
	out := run(t, Systemd, debianHost(t).env())
	units := items(t, out, "units")
	same(t, "only the Odoo units are listed (ssh.service is not)", len(units), 2)
	for id, unit := range map[string]string{"F1": "odoo18.service", "F2": "odoo19.service"} {
		want := sub(t, expected(t, id), "runtime")
		got := find(t, units, "unit", unit)
		same(t, id+" active_state", got["active_state"], want["active_state"])
		same(t, id+" sub_state", got["sub_state"], want["sub_state"])
		same(t, id+" user", got["user"], want["user"])
		proc := sub(t, got, "process")
		same(t, id+" interpreter_argv0", proc["argv0"], want["interpreter_argv0"])
		same(t, id+" interpreter_verified", proc["interpreter_verified"], want["interpreter_verified"])
		same(t, id+" config_path", proc["config_path"], want["config_path"])
		_, hasSecret := proc["secret_options"].(M)["db_password"]
		same(t, id+" the command line carries a password option", hasSecret, want["cmdline_has_password_option"] == true)
	}
}

func TestOdooFilesReportsF1(t *testing.T) {
	out := run(t, OdooFiles, debianHost(t).env())
	want := expected(t, "F1")
	rt := sub(t, want, "runtime")
	cfg := find(t, items(t, out, "configs"), "path", rt["config_path"].(string))
	f := sub(t, cfg, "fields")
	for _, k := range []string{"data_dir", "db_host", "db_port", "db_user", "db_name", "http_port", "proxy_mode"} {
		same(t, "F1 "+k, f[k], rt[k])
	}
	same(t, "F1 addons_path", csv(f["addons_path"]), rt["addons_path"])
	same(t, "F1 secret keys are reported as present", fmt.Sprint(sub(t, cfg, "secret_keys")), "map[admin_passwd:map[present:true] db_password:map[present:true]]")
	same(t, "F1 version", sub(t, cfg, "version")["value"], rt["version"])
	same(t, "F1 version source", sub(t, cfg, "version")["source"], rt["version_source"])
	same(t, "F1 release.py", sub(t, cfg, "release")["path"], rt["release_py"])
	same(t, "F1 edition", sub(t, cfg, "edition")["value"], rt["edition"])
	same(t, "F1 edition source", sub(t, cfg, "edition")["source"], rt["edition_source"])
	dups := items(t, cfg, "duplicates")
	same(t, "F1 one duplicated module", len(dups), 1)
	same(t, "F1 duplicate module", dups[0]["module"], want["duplicate_modules"])
	same(t, "F1 duplicate paths", csv(dups[0]["paths"]), want["duplicate_in_paths"])
	same(t, "F1 shadowed path", csv(dups[0]["shadowed"]), want["shadowed_path"])
	same(t, "F1 database candidate", items(t, cfg, "database_candidates")[0]["name"], want["databases"])
	same(t, "F1 database candidates are unverified", items(t, cfg, "database_candidates")[0]["verified"], false)
	same(t, "F1 filestore", items(t, cfg, "filestores")[0]["path"], want["filestores"])
}

func TestOdooFilesReportsF2WithItsThreeDatabases(t *testing.T) {
	out := run(t, OdooFiles, debianHost(t).env())
	want := expected(t, "F2")
	rt := sub(t, want, "runtime")
	cfg := find(t, items(t, out, "configs"), "path", rt["config_path"].(string))
	f := sub(t, cfg, "fields")
	for _, k := range []string{"dbfilter", "list_db", "http_port", "db_user", "data_dir"} {
		same(t, "F2 "+k, f[k], rt[k])
	}
	same(t, "F2 version", sub(t, cfg, "version")["value"], rt["version"])
	same(t, "F2 edition", sub(t, cfg, "edition")["value"], rt["edition"])
	var names, stores []string
	for _, c := range items(t, cfg, "database_candidates") {
		names = append(names, c["name"].(string))
	}
	for _, s := range items(t, cfg, "filestores") {
		stores = append(stores, s["path"].(string))
	}
	same(t, "F2 databases", strings.Join(names, ","), want["databases"])
	same(t, "F2 filestores", strings.Join(stores, ","), want["filestores"])
}

func TestComposeReportsF3AndF4FromTheImageNameAlone(t *testing.T) {
	out := run(t, Compose, composeHost(t).env())
	cs := items(t, out, "containers")
	same(t, "five containers", len(cs), 5)
	check := func(id, key, project string) {
		want := sub(t, expected(t, id), key)
		got := find(t, find2(t, cs, project, "odoo"), "name", project+"-odoo-1")
		odoo := sub(t, got, "odoo")
		same(t, id+" image", got["image"], want["image"])
		same(t, id+" version", sub(t, odoo, "version")["value"], want["version"])
		same(t, id+" version source", sub(t, odoo, "version")["source"], want["version_source"])
		same(t, id+" edition", sub(t, odoo, "edition")["value"], want["edition"])
		same(t, id+" edition source", sub(t, odoo, "edition")["source"], want["edition_source"])
		same(t, id+" project", got["project"], project)
	}
	check("F3", "runtime", "shop")
	check("F4", "runtime_erp18", "erp18")
	check("F4", "runtime_erp19", "erp19")
	e19 := find(t, find2(t, cs, "erp19", "odoo"), "service", "odoo")
	same(t, "F4 erp19 shares erp18_default (expected reaches_postgres_through_network)", fmt.Sprint(e19["networks"]), "[erp18_default erp19_default]")

	want := sub(t, expected(t, "F3"), "runtime")
	shop := find(t, find2(t, cs, "shop", "odoo"), "service", "odoo")
	same(t, "F3 the misleading variable is evidence, not the answer", sub(t, shop, "evidence")["env_odoo_version"], "19.0")
	same(t, "F3 secret env names", fmt.Sprint(sub(t, shop, "env_secret_keys")), "map[DB_PASSWORD:map[present:true]]")
	m := shop["mounts"].([]any)[0].(M)
	same(t, "F3 mount", fmt.Sprintf("%s:%s:%s", m["source"], m["destination"], m["mode"]), want["mount"])
	same(t, "F3 config in container", sub(t, shop, "config")["path_in_container"], want["config_path_in_container"])
	same(t, "F3 config on host", sub(t, shop, "config")["path_on_host"], want["config_path_on_host"])
	db := find(t, find2(t, cs, "shop", "db"), "service", "db")
	same(t, "F3 db service image", db["image"], sub(t, expected(t, "F3"), "database_service")["image"])
	if _, odoo := db["odoo"]; odoo {
		t.Error("postgres:16 was taken for an Odoo runtime")
	}
	same(t, "F4 shared postgres image", find(t, find2(t, cs, "erp18", "db"), "service", "db")["image"], sub(t, expected(t, "F4"), "postgres")["image"])
}

func find2(t *testing.T, list []M, project, service string) []M {
	t.Helper()
	var out []M
	for _, e := range list {
		if e["project"] == project && e["service"] == service {
			out = append(out, e)
		}
	}
	return out
}

func TestOdooFilesReadsAMountedComposeConfigurationWhenTheHostAllowsIt(t *testing.T) {
	out := run(t, OdooFiles, composeHost(t).env())
	want := sub(t, expected(t, "F3"), "runtime")
	cfg := find(t, items(t, out, "configs"), "path", want["config_path_on_host"].(string))
	f := sub(t, cfg, "fields")
	for _, k := range []string{"db_host", "db_user", "db_name", "http_port"} {
		same(t, "F3 "+k, f[k], want[k])
	}
	same(t, "F3 origin", csv(cfg["origins"]), "compose:shop/odoo")
}

func TestEdgeReportsTheTraefikRouteOfF3(t *testing.T) {
	out := run(t, Edge, composeHost(t).env())
	want := sub(t, expected(t, "F3"), "route")
	r := find(t, items(t, out, "routes"), "kind", "traefik")
	same(t, "router", r["router"], want["router"])
	same(t, "rule", r["rule"], want["rule"])
	same(t, "entrypoints", r["entrypoints"], want["entrypoints"])
	same(t, "cert resolver", r["cert_resolver"], want["cert_resolver"])
	same(t, "service port", r["service_port"], want["service_port"])
	same(t, "server name", csv(r["server_names"]), want["server_name"])
}

func TestEdgeReportsTheNginxSiteAndCertificateOfF5(t *testing.T) {
	out := run(t, Edge, ubuntuHost(t).env())
	want := sub(t, expected(t, "F5"), "route")
	r := find(t, items(t, out, "routes"), "kind", "nginx")
	same(t, "file", r["file"], want["site_link"])
	same(t, "server name", csv(r["server_names"]), want["server_name"])
	same(t, "proxy_pass", csv(r["proxy_pass"]), want["proxy_pass"])
	same(t, "listen", csv(r["listen"]), "443")
	c := items(t, out, "certificates")[0]
	same(t, "certificate read", c["path"], want["certificate"])
	same(t, "subject", c["subject"], want["certificate_subject"])
	same(t, "expiry", c["not_after"], want["certificate_not_after"])
	for _, p := range []string{"/etc/letsencrypt/live/shop.example.test/privkey.pem"} {
		if _, err := ubuntuHost(t).ReadFile(context.Background(), p); err == nil {
			t.Errorf("the fake allows %s: the test would prove nothing", p)
		}
	}
	same(t, "the Nginx probe", sub(t, out, "probes", "nginx")["status"], StatusOK)
}

func TestF5ConfigurationOutsideTheAllowListIsDeniedWithItsPattern(t *testing.T) {
	out := run(t, OdooFiles, ubuntuHost(t).env())
	want := expected(t, "F5")
	cfg := find(t, items(t, out, "configs"), "path", sub(t, want, "runtime")["config_path"].(string))
	same(t, "status", cfg["status"], StatusDenied)
	same(t, "the missing pattern", csv(cfg["missing"]), want["missing_permission_pattern"])
	same(t, "version stays unknown", sub(t, cfg, "version")["value"], "unknown")
	same(t, "edition stays unknown", sub(t, cfg, "edition")["value"], "unknown")
	p := sub(t, out, "probes", "configs")
	same(t, "probe status", p["status"], StatusDenied)
	same(t, "probe missing", csv(p["missing"]), want["missing_permission_pattern"])
	if _, ok := cfg["fields"]; ok {
		t.Error("fields were reported for a configuration that was not read")
	}
}

func TestF6HasNoDockerButItsOtherProbesStillAnswer(t *testing.T) {
	h := ubuntuHost(t)
	comp := run(t, Compose, h.env())
	same(t, "docker probe", sub(t, comp, "probes", "docker")["status"], StatusUnsupported)
	same(t, "no containers", sub(t, comp, "containers")["count"], int64(0))
	for _, f := range []func(context.Context, Env) (M, error){Systemd, OdooFiles, Edge} {
		out := run(t, f, h.env())
		for name, p := range sub(t, out, "probes") {
			if name == "traefik" {
				same(t, "the traefik probe needs Docker too", p.(M)["status"], StatusUnsupported)
			} else if p.(M)["status"] == StatusUnsupported {
				t.Errorf("probe %s is unsupported on F6 though it does not need Docker", name)
			}
		}
	}
	same(t, "the Nginx site is still found", len(items(t, run(t, Edge, h.env()), "routes")), 1)
}

func TestAPodmanSocketIsUnsupportedByName(t *testing.T) {
	h := composeHost(t)
	h.docker["/version"] = `{"Components":[{"Name":"Podman Engine"}]}`
	out := run(t, Compose, h.env())
	p := sub(t, out, "probes", "docker")
	same(t, "status", p["status"], StatusUnsupported)
	same(t, "detail", p["detail"], "podman")
}

func TestAHelperThatCannotBeReachedIsAnErrorStatusNotAFailedTask(t *testing.T) {
	h := composeHost(t)
	h.dockerE = fmt.Errorf("helper not reachable: dial unix /nowhere")
	out := run(t, Compose, h.env())
	same(t, "status", sub(t, out, "probes", "docker")["status"], StatusError)
	same(t, "detail", sub(t, out, "probes", "docker")["detail"], "helper_unreachable")
}

var _ = helper.CodeRefused
