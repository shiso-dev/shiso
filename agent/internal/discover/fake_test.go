package discover

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// secret is the planted secret of the tests: it is written into every configuration, a command line
// and a container environment of the fake hosts, and must reach no output.
const secret = "PLANTED-7f3a91c2e8b04d5aa6c1-SECRET"

const fixtures = "../../../deploy/dev/fixtures/m03"

// fakeHost is a helper-shaped view of one fixture host: the same allow-list rule (a pattern match on
// the canonical path), the same `refused` for what is not listed and `not_found` for what is listed
// and missing, and the same dir.list rule for listable directories.
type fakeHost struct {
	files   map[string]string
	links   map[string]string
	allow   []string
	units   []helper.Unit
	shows   map[string]string
	docker  map[string]string
	dockerE error
	procs   map[int64]string
	proc    map[string]string // other files of /proc; nil: this host is not asked for them
	big     int               // extra files per directory, to exercise the caps
}

func (h *fakeHost) env() Env {
	env := Env{H: h, Cmdline: func(pid int64) ([]byte, error) {
		if s, ok := h.procs[pid]; ok {
			return []byte(s), nil
		}
		return nil, os.ErrNotExist
	}}
	if h.proc != nil {
		env.Proc = func(name string) (io.ReadCloser, error) {
			if s, ok := h.proc[name]; ok {
				return io.NopCloser(strings.NewReader(s)), nil
			}
			return nil, os.ErrNotExist
		}
	}
	return env
}

func (h *fakeHost) canonical(p string) string {
	if t, ok := h.links[p]; ok {
		return t
	}
	return p
}

func (h *fakeHost) allowed(p string) bool {
	for _, pat := range h.allow {
		if ok, _ := path.Match(pat, p); ok {
			return true
		}
	}
	return false
}

func (h *fakeHost) listable(dir string) bool {
	for _, pat := range h.allow {
		d := path.Dir(pat)
		if strings.ContainsAny(path.Base(pat), "*?[") || strings.ContainsAny(d, "*?[") {
			if ok, _ := path.Match(d, dir); ok {
				return true
			}
		}
	}
	return false
}

func refused() error { return &helper.Error{Code: helper.CodeRefused, Message: "path not allowed"} }

func (h *fakeHost) ReadFile(_ context.Context, p string) ([]byte, error) {
	c := h.canonical(p)
	if !h.allowed(c) {
		return nil, refused()
	}
	s, ok := h.files[c]
	if !ok {
		return nil, &helper.Error{Code: helper.CodeNotFound, Message: "no such file"}
	}
	return []byte(s), nil
}

func (h *fakeHost) ListDir(_ context.Context, dir string) (helper.Listing, error) {
	if !h.listable(dir) {
		return helper.Listing{}, refused()
	}
	seen := map[string]string{}
	add := func(full, kind string) {
		if rest, ok := strings.CutPrefix(full, dir+"/"); ok {
			name, tail, nested := strings.Cut(rest, "/")
			if nested && tail != "" {
				kind = "dir"
			}
			if seen[name] != "dir" {
				seen[name] = kind
			}
		}
	}
	for f := range h.files {
		add(f, "file")
	}
	for l := range h.links {
		add(l, "symlink")
	}
	for i := 0; i < h.big; i++ {
		seen[fmt.Sprintf("bulk%05d", i)] = "dir"
	}
	if len(seen) == 0 {
		return helper.Listing{}, &helper.Error{Code: helper.CodeNotFound, Message: "no such directory"}
	}
	names := make([]string, 0, len(seen))
	for n := range seen {
		names = append(names, n)
	}
	sort.Strings(names)
	l := helper.Listing{Count: len(names)}
	for _, n := range names {
		if len(l.Entries) == helper.MaxListEntries {
			l.Truncated = true
			break
		}
		l.Entries = append(l.Entries, helper.DirEntry{Name: n, Type: seen[n]})
	}
	return l, nil
}

func (h *fakeHost) DockerGet(_ context.Context, p string) (int, []byte, error) {
	if h.dockerE != nil {
		return 0, nil, h.dockerE
	}
	body, ok := h.docker[p]
	if !ok {
		return 404, []byte(`{"message":"no such container"}`), nil
	}
	return 200, []byte(body), nil
}

func (h *fakeHost) SystemdShow(_ context.Context, unit string, _ ...string) (string, error) {
	if s, ok := h.shows[unit]; ok {
		return s, nil
	}
	return "", &helper.Error{Code: helper.CodeUnavailable, Message: "no such unit"}
}

func (h *fakeHost) ListUnits(context.Context) (helper.UnitListing, error) {
	return helper.UnitListing{Units: h.units, Count: len(h.units)}, nil
}

// loadFixture puts files/<os> of the fixture tree into the host, with the planted secret filled in.
func (h *fakeHost) loadFixture(t *testing.T, os_ string) {
	t.Helper()
	root := filepath.Join(fixtures, "files", os_)
	err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, rerr := os.ReadFile(p)
		if rerr != nil {
			return rerr
		}
		rel, _ := filepath.Rel(root, p)
		h.files["/"+filepath.ToSlash(rel)] = strings.ReplaceAll(string(b), "@@SECRET@@", secret)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func newHost(allow ...string) *fakeHost {
	return &fakeHost{files: map[string]string{}, links: map[string]string{}, shows: map[string]string{}, docker: map[string]string{},
		procs: map[int64]string{}, allow: append(append([]string{}, helper.DefaultAllowPaths...), allow...)}
}

func (h *fakeHost) addUnit(name, user string, pid int64, cmdline string) {
	h.units = append(h.units, helper.Unit{Name: name, Load: "loaded", Active: "active", Sub: "running"})
	h.shows[name] = fmt.Sprintf("Id=%s\nLoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\nFragmentPath=/etc/systemd/system/%s\nMainPID=%d\nUser=%s\n", name, name, pid, user)
	h.procs[pid] = cmdline
}

// debianHost is host-debian of the stub fixtures: F1 and F2 (the files of the build, the stub trees of
// build.sh, the filestores) with the helper.toml the build writes (the default list plus the custom paths).
func debianHost(t *testing.T) *fakeHost {
	h := newHost("/opt/acme/*.conf", "/opt/acme19/*.conf", "/opt/acme/odoo/odoo/release.py", "/opt/acme19/odoo/odoo/release.py",
		"/opt/acme/odoo/odoo/addons/*", "/opt/acme/enterprise/*", "/opt/acme/custom/*", "/opt/acme19/odoo/odoo/addons/*", "/opt/acme19/enterprise/*",
		"/var/lib/odoo18/filestore/*", "/var/lib/odoo19/filestore/*")
	h.loadFixture(t, "debian")
	for _, tree := range []struct{ root, major string }{{"/opt/acme", "18"}, {"/opt/acme19", "19"}} {
		h.files[tree.root+"/odoo/odoo/release.py"] = "RELEASE_LEVELS = [ALPHA, BETA, RELEASE_CANDIDATE, FINAL] = ['alpha', 'beta', 'candidate', 'final']\nversion_info = (" + tree.major + ", 0, 0, FINAL, 0, '')\n"
		for _, m := range []string{"base", "sale", "account"} {
			h.files[tree.root+"/odoo/odoo/addons/"+m+"/__manifest__.py"] = "{'name': '" + m + "'}"
		}
		for _, m := range []string{"web_enterprise", "account_accountant", "web_studio"} {
			h.files[tree.root+"/enterprise/"+m+"/__manifest__.py"] = "{'name': '" + m + "'}"
		}
	}
	for _, d := range []string{"/var/lib/odoo18/filestore/acme_prod", "/var/lib/odoo19/filestore/acme_main", "/var/lib/odoo19/filestore/acme_staging", "/var/lib/odoo19/filestore/beta_prod"} {
		h.files[d+"/ab/ab0123456789"] = "fixture"
	}
	h.addUnit("odoo18.service", "odoo", 1801, "/bin/sh\x00/usr/local/bin/odoo-stub\x00-c\x00/opt/acme/odoo.conf\x00")
	h.addUnit("odoo19.service", "odoo", 1901, "/bin/sh\x00/usr/local/bin/odoo-stub\x00-c\x00/opt/acme19/odoo.conf\x00--db_password="+secret+"\x00")
	h.units = append(h.units, helper.Unit{Name: "ssh.service", Load: "loaded", Active: "active", Sub: "running"})
	return h
}

// ubuntuHost is host-ubuntu: F5 (a configuration outside the allow-list, an Nginx site and a
// certificate) and F6 (a supervisord Odoo, no Docker socket).
func ubuntuHost(t *testing.T) *fakeHost {
	h := newHost()
	h.loadFixture(t, "ubuntu")
	for _, n := range []string{"cert", "fullchain", "chain", "privkey"} {
		h.links["/etc/letsencrypt/live/shop.example.test/"+n+".pem"] = "/etc/letsencrypt/archive/shop.example.test/" + n + "1.pem"
	}
	h.links["/etc/nginx/sites-enabled/shop.conf"] = "/etc/nginx/sites-available/shop.conf"
	h.addUnit("odoo-shop.service", "odoo", 2001, "/bin/sh\x00/usr/local/bin/odoo-stub\x00-c\x00/opt/shop/odoo.conf\x00")
	h.dockerE = &helper.Error{Code: helper.CodeUnavailable, Message: "cannot reach the Docker Engine"}
	return h
}

type fakeContainer struct {
	id, project, service, image string
	env                         []string
	labels                      map[string]string
	mounts                      []map[string]any
	cmd                         []string
}

// composeHost is host-debian seen through its Docker socket: F3 (project shop) and F4 (erp18, erp19).
func composeHost(t *testing.T) *fakeHost {
	h := newHost("/srv/m03/*/odoo.conf") // what the operator adds so the mounted configurations are readable
	for _, p := range []string{"shop", "erp18", "erp19"} {
		b, err := os.ReadFile(filepath.Join(fixtures, "files/dind/srv/m03", p, "odoo.conf"))
		if err != nil {
			t.Fatal(err)
		}
		h.files["/srv/m03/"+p+"/odoo.conf"] = strings.ReplaceAll(string(b), "@@SECRET@@", secret)
	}
	odooEnv := []string{"PATH=/usr/bin", "ODOO_VERSION=19.0", "ODOO_RC=/etc/odoo/odoo.conf", "DB_PASSWORD=" + secret}
	traefik := map[string]string{
		"traefik.enable":                                      "true",
		"traefik.http.routers.shop.rule":                      "Host(`shop.example.test`)",
		"traefik.http.routers.shop.entrypoints":               "websecure",
		"traefik.http.routers.shop.tls.certresolver":          "letsencrypt",
		"traefik.http.services.shop.loadbalancer.server.port": "8069",
		"traefik.http.middlewares.auth.basicauth.users":       "admin:" + secret,
	}
	cs := []fakeContainer{
		{"a1b2c3d4e5f6", "shop", "odoo", "odoo-18-enterprise:latest", odooEnv, traefik, bind("/srv/m03/shop/odoo.conf"), []string{"sleep", "infinity"}},
		{"b1b2c3d4e5f6", "shop", "db", "postgres:16", []string{"POSTGRES_PASSWORD=" + secret}, nil, nil, []string{"sleep", "infinity"}},
		{"c1b2c3d4e5f6", "erp18", "odoo", "odoo-18-enterprise:latest", odooEnv, nil, bind("/srv/m03/erp18/odoo.conf"), []string{"sleep", "infinity"}},
		{"d1b2c3d4e5f6", "erp18", "db", "postgres:16", nil, nil, nil, []string{"sleep", "infinity"}},
		{"e1b2c3d4e5f6", "erp19", "odoo", "odoo-19-combine:latest", odooEnv, nil, bind("/srv/m03/erp19/odoo.conf"), []string{"sleep", "infinity"}},
	}
	h.setContainers(cs)
	return h
}

func bind(src string) []map[string]any {
	return []map[string]any{{"Type": "bind", "Source": src, "Destination": "/etc/odoo/odoo.conf", "Mode": "ro", "RW": false}}
}

func (h *fakeHost) setContainers(cs []fakeContainer) {
	h.docker["/version"] = `{"Version":"29.0","Components":[{"Name":"Engine"}]}`
	h.docker["/info"] = `{"Swarm":{"LocalNodeState":"inactive"}}`
	var list []map[string]any
	for _, c := range cs {
		labels := map[string]string{"com.docker.compose.project": c.project, "com.docker.compose.service": c.service, "com.docker.compose.config-files": "/srv/m03/" + c.project + "/compose.yaml"}
		for k, v := range c.labels {
			labels[k] = v
		}
		list = append(list, map[string]any{"Id": c.id + strings.Repeat("0", 52), "Names": []string{"/" + c.project + "-" + c.service + "-1"}, "Image": "sha256:" + strings.Repeat("a", 64),
			"State": "running", "Labels": labels, "Ports": []map[string]any{{"IP": "0.0.0.0", "PrivatePort": 8069, "PublicPort": 18069, "Type": "tcp"}},
			"NetworkSettings": map[string]any{"Networks": networksOf(c.project)}})
		h.docker["/containers/"+c.id+strings.Repeat("0", 52)+"/json"] = mustJSON(map[string]any{
			"Name":   "/" + c.project + "-" + c.service + "-1",
			"Config": map[string]any{"Image": c.image, "Env": c.env, "Cmd": c.cmd, "Entrypoint": []string{}, "Labels": labels},
			"State":  map[string]any{"Status": "running"}, "Mounts": c.mounts,
		})
	}
	h.docker["/containers/json?all=true"] = mustJSON(list)
}

func mustJSON(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return string(b)
}

// networksOf: every project has its own default network; erp19 also joins erp18's (F4), which is
// how its "db" resolves to erp18's PostgreSQL.
func networksOf(project string) map[string]any {
	nets := map[string]any{project + "_default": map[string]any{}}
	if project == "erp19" {
		nets["erp18_default"] = map[string]any{}
	}
	return nets
}

// ReadDropIn has the helper's rule: a path that systemd names for this unit.
func (h *fakeHost) ReadDropIn(_ context.Context, unit, p string) ([]byte, error) {
	_, paths, _ := strings.Cut(h.shows[unit], "DropInPaths=")
	paths, _, _ = strings.Cut(paths, "\n")
	if !slices.Contains(strings.Fields(paths), p) {
		return nil, refused()
	}
	if s, ok := h.files[p]; ok {
		return []byte(s), nil
	}
	return nil, &helper.Error{Code: helper.CodeNotFound, Message: "no such file"}
}
