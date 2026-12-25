package discover

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
)

// one is a server with one Odoo container of project a, changed by set.
func one(t *testing.T, set func(inspect map[string]any, h *fakeHost)) (M, *fakeHost) {
	t.Helper()
	h := newHost()
	id := "a1b2c3d4e5f6" + strings.Repeat("0", 52)
	in := map[string]any{
		"Name": "/a-odoo-1", "Mounts": bind("/a.conf"), "State": map[string]any{"Status": "running"},
		"Config": map[string]any{"Image": "odoo:19", "Hostname": "a1b2c3d4e5f6", "Entrypoint": []string{"/entrypoint.sh"}, "Cmd": []string{"odoo"},
			"Env": []string{"HOST=db", "PASSWORD=" + secret, "POSTGRES_PASSWORD=" + secret, "PGPASSWORD=" + secret}, "Labels": map[string]string{}},
		"HostConfig": map[string]any{},
		"NetworkSettings": map[string]any{"Networks": map[string]any{"a_default": map[string]any{
			"Aliases": []string{"odoo"}, "DNSNames": []string{"a-odoo-1", "odoo"}, "IPAddress": "172.18.0.2", "IPPrefixLen": 16, "Gateway": "172.18.0.1"}}},
	}
	h.docker["/info"] = `{"Swarm":{"LocalNodeState":"inactive"}}`
	if set != nil {
		set(in, h)
	}
	h.docker["/version"] = `{"Version":"29.0","Components":[{"Name":"Engine"}]}`
	h.docker["/containers/"+id+"/json"] = mustJSON(in)
	h.docker["/containers/json?all=true"] = mustJSON([]any{map[string]any{"Id": id, "Names": []string{"/a-odoo-1"}, "Image": "odoo:19", "State": "running",
		"NetworkSettings": in["NetworkSettings"]}})
	out := run(t, Compose, h.env())
	if s := fmt.Sprint(out); strings.Contains(s, secret) {
		t.Errorf("a password left the server: %s", s)
	}
	return items(t, out, "containers")[0], h
}

func config(in map[string]any) map[string]any { return in["Config"].(map[string]any) }

func databaseOf(e M) M {
	if c, ok := e["command"].(M); ok {
		return c["database"].(M)
	}
	return e["process"].(M)["database"].(M)
}

func TestTheOfficialImagesVariablesAreSentWithoutAPassword(t *testing.T) {
	e, _ := one(t, nil)
	d := databaseOf(e)
	same(t, "database", fmt.Sprint(d), "map[command:map[] own_names:[a1b2c3d4e5f6] script:true unclear:false variables:map[HOST:db]]")
	same(t, "endpoints", fmt.Sprint(e["endpoints"]), "[map[addresses:[172.18.0.2/16] gateways:[172.18.0.1] names:[a-odoo-1 a1b2c3d4e5f6 odoo] network:a_default]]")
}

func TestWhatADatabaseCommandSays(t *testing.T) {
	uri := "postgresql://odoo:" + secret + "@db/acme"
	for name, c := range map[string]struct {
		cmd, env      []string
		want          string // of the command and the variables
		script, clear bool
	}{
		"values":            {[]string{"odoo", "--db_host=pg", "--db_port", "5433", "-dacme", "--db-filter=^acme$"}, nil, "map[database:acme db_host:pg db_port:5433 dbfilter:^acme$] map[]", true, true},
		"first word a flag": {[]string{"--database", "a,b"}, nil, "map[database:a,b] map[]", true, true},
		"two dashes":        {[]string{"--", "-d", "acme"}, nil, "map[database:acme] map[]", true, true},
		"another program":   {[]string{"/start.sh"}, []string{"HOST=" + secret}, "map[] map[]", false, false},
		"a shell":           {[]string{"bash", "-c", "odoo -d x"}, []string{"HOST=db"}, "map[] map[]", false, false},
		"a password":        {[]string{"odoo", "-w", secret, "--db_password=" + secret, "-w" + secret}, nil, "map[] map[]", true, true},
		"a wide filter":     {[]string{"odoo", "--db-filter=.*" + secret}, nil, "map[dbfilter:.*] map[]", true, true},
		"twice the same":    {[]string{"odoo", "-d", "a", "--database=a"}, nil, "map[database:a] map[]", true, true},
		"twice":             {[]string{"odoo", "-d", "a", "--database=b"}, nil, "map[database:a] map[]", true, false},
		"abbreviated":       {[]string{"odoo", "--db_h=pg"}, nil, "map[] map[]", true, false},
		"a database URL":    {[]string{"odoo", "-d", uri}, nil, "map[] map[]", true, false},
		"variables":         {[]string{"odoo"}, []string{"PORT=5433", "DB_PORT_5432_TCP_ADDR=10.0.0.5", "PGHOST=pg", "PGDATABASE=a", "ODOO_DBFILTER=x"}, "map[] map[DB_PORT_5432_TCP_ADDR:10.0.0.5 ODOO_DBFILTER:.* PGDATABASE:a PGHOST:pg PORT:5433]", true, true},
		"an empty HOST":     {[]string{"odoo"}, []string{"HOST="}, "map[] map[]", true, true},
		"an empty PGHOST":   {[]string{"odoo"}, []string{"PGHOST="}, "map[] map[]", true, false},
		"a service file":    {[]string{"odoo"}, []string{"PGSERVICE=x"}, "map[] map[]", true, false},
		"an address beside": {[]string{"odoo"}, []string{"PGHOSTADDR=10.0.0.5"}, "map[] map[]", true, false},
		"a URL as host":     {[]string{"odoo"}, []string{"HOST=" + uri}, "map[] map[]", true, false},
		"other variables":   {[]string{"odoo"}, []string{"SMTP_HOST=" + secret, "PGUSER=odoo", "USER=" + secret}, "map[] map[]", true, true},
	} {
		e, _ := one(t, func(in map[string]any, _ *fakeHost) { config(in)["Cmd"], config(in)["Env"] = c.cmd, c.env })
		d := databaseOf(e)
		same(t, name, fmt.Sprint(d["command"], " ", d["variables"], " ", d["script"], " ", !d["unclear"].(bool)), fmt.Sprint(c.want, " ", c.script, " ", c.clear))
	}
}

func TestWhatAContainerItselfSaysAboutNames(t *testing.T) {
	e, _ := one(t, func(in map[string]any, _ *fakeHost) {
		in["HostConfig"] = map[string]any{"ExtraHosts": []string{"db:10.0.0.9"}, "Links": []string{"/pg:/a-odoo-1/postgres"}}
	})
	same(t, "own names", fmt.Sprint(databaseOf(e)["own_names"]), "[a1b2c3d4e5f6 db postgres]")
	for _, at := range []string{"/entrypoint.sh", "/etc/hosts", "/etc", "/etc/resolv.conf"} {
		e, _ := one(t, func(in map[string]any, _ *fakeHost) {
			in["Mounts"] = append(bind("/a.conf"), map[string]any{"Type": "bind", "Source": "/x", "Destination": at})
		})
		same(t, at, databaseOf(e)["unclear"], true)
	}
}

// Without all of the names nobody can say that only one container answers to one of them.
func TestTheNamesAreSentCompletelyOrNotAtAll(t *testing.T) {
	for name, set := range map[string]func(map[string]any, *fakeHost){
		"swarm":     func(_ map[string]any, h *fakeHost) { h.docker["/info"] = `{"Swarm":{"LocalNodeState":"active"}}` },
		"no answer": func(_ map[string]any, h *fakeHost) { delete(h.docker, "/info") },
		"many names": func(in map[string]any, _ *fakeHost) {
			n := in["NetworkSettings"].(map[string]any)["Networks"].(map[string]any)["a_default"].(map[string]any)
			for i := range 40 {
				n["Aliases"] = append(n["Aliases"].([]string), fmt.Sprint("n", i))
			}
		},
	} {
		e, _ := one(t, set)
		if e["endpoints"] != nil {
			t.Errorf("%s: %v", name, e["endpoints"])
		}
	}
}

// A PostgreSQL from plain docker run, and whatever else a name can lead to.
func TestPlainContainersThatAnOdooMayUseAreListed(t *testing.T) {
	h := newHost()
	h.setContainers([]fakeContainer{
		{"a1b2c3d4e5f6", "", "pg", "pgvector/pgvector:pg17", []string{"PG_MAJOR=17", "PGDATA=/data/" + secret}, nil, nil, []string{"postgres"}},
		{"b1b2c3d4e5f6", "", "pooler", "pgbouncer", nil, nil, nil, nil},
		{"c1b2c3d4e5f6", "", "other", "redis", nil, nil, nil, nil},
	})
	var list []map[string]any
	if err := json.Unmarshal([]byte(h.docker["/containers/json?all=true"]), &list); err != nil {
		t.Fatal(err)
	}
	list[0]["NetworkSettings"] = map[string]any{"Networks": map[string]any{"bridge": nil}}
	list[2]["NetworkSettings"] = map[string]any{"Networks": map[string]any{"bridge": nil}}
	h.docker["/containers/json?all=true"] = mustJSON(list)
	out := run(t, Compose, h.env())
	got := items(t, out, "containers")
	same(t, "listed", len(got), 2)
	same(t, "is PostgreSQL", fmt.Sprint(got[0]["postgres"], got[1]["postgres"]), "true <nil>")
	if strings.Contains(fmt.Sprint(out), secret) {
		t.Error("a value left the server")
	}
}

func TestWhatAUnitSaysAboutItsDatabase(t *testing.T) {
	for name, c := range map[string]struct{ file, want string }{
		"plain":           {"Environment=PGHOST=pg \"PGPORT=5433\"\nEnvironment='ODOO_DBFILTER=^a$'", "map[ODOO_DBFILTER:^a$ PGHOST:pg PGPORT:5433] false"},
		"not the image's": {"Environment=HOST=" + secret, "map[] false"},
		"a file":          {"EnvironmentFile=-/etc/default/odoo", "map[] true"},
		"blanks":          {"Environment = PGHOST=pg\nEnvironmentFile =-/etc/default/odoo", "map[PGHOST:pg] true"},
		"only blanks":     {"Environment = PGHOST=pg", "map[PGHOST:pg] false"},
		"next line":       {"Environment=LANG=C \\\n  PGHOST=pg", "map[PGHOST:pg] false"},
		"env":             {"ExecStart=/usr/bin/env PGHOST=pg /opt/odoo-bin", "map[] true"},
		"passed on":       {"PassEnvironment=PGHOST", "map[] true"},
		"a comment":       {"# Environment=PGHOST=pg", "map[] false"},
		"two that differ": {"Environment=PGHOST=a\nEnvironment=PGHOST=b", "map[PGHOST:b] false"},
		"with a password": {"Environment=PGHOST=pg PGPASSWORD=" + secret, "map[PGHOST:pg] false"},
		"a specifier":     {"Environment=PGDATABASE=%i", "map[] true"},
		"a quoted blank":  {`Environment="PGDATABASE=a b"`, "map[] true"},
	} {
		h := newHost()
		h.addUnit("odoo.service", "odoo", 7, "/usr/bin/python3\x00/opt/odoo-bin\x00-c\x00/etc/odoo.conf\x00-d\x00acme\x00")
		h.files["/etc/systemd/system/odoo.service"] = "[Service]\nExecStart=/usr/bin/python3 /opt/odoo-bin\n" + c.file + "\n"
		out := run(t, Systemd, h.env())
		d := databaseOf(find(t, items(t, out, "units"), "unit", "odoo.service"))
		same(t, name, fmt.Sprint(d["variables"], " ", d["unclear"]), c.want)
		same(t, name, fmt.Sprint(d["command"], d["script"]), "map[database:acme] false")
		if strings.Contains(fmt.Sprint(out), secret) {
			t.Errorf("%s: a value left the server", name)
		}
	}
}

func TestAConfigurationThatCanBeReadInTwoWaysSaysSo(t *testing.T) {
	for name, c := range map[string]struct {
		file string
		want any
	}{
		"plain":                  {"[options]\ndb_host = db\n", nil},
		"a colon":                {"[options]\ndb_host: db\n", true},
		"another section":        {"[options]\ndb_name = a\n[x]\ndb_host = pg\n", true},
		"goes on with an option": {"[options]\naddons_path = /a\n  db_host = pg\n", true},
		"a URL":                  {"[options]\ndb_name = postgresql://odoo:" + secret + "@db/a\n", true},
	} {
		h := newHost("/a.conf")
		h.addUnit("odoo.service", "odoo", 7, "/opt/odoo-bin\x00-c\x00/a.conf\x00")
		h.files["/a.conf"] = c.file
		out := run(t, OdooFiles, h.env())
		same(t, name, fmt.Sprint(items(t, out, "configs")[0]["unclear"]), fmt.Sprint(c.want))
		if strings.Contains(fmt.Sprint(out), secret) {
			t.Errorf("%s: a password left the server", name)
		}
	}
}
