package jobs

// What a deploy is refused for, because its code could reach what belongs to no Odoo: every way to another role of
// this system user, and every database that is reached.

import (
	"context"
	"fmt"
	"os"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

const (
	noDatabases  = `{"found":true,"strong":false,"databases":[],"doors":[]}`
	superuser    = `{"found":true,"strong":true,"super":true,"databases":[["prod",true,true]],"doors":[]}`
	reachesElse  = `{"found":true,"strong":false,"databases":[["else",true,true,false,"acme"]],"doors":[]}`
	pg5433       = "/run/second"
	trustForAll  = `{"type":"local","database":["all"],"user_name":["all"],"auth_method":"trust","options":null,"error":null}`
	mapped       = `{"type":"local","database":["all"],"user_name":["all"],"auth_method":"peer","options":["map=m"],"error":null}`
	refusedStart = "could reach what belongs to no Odoo"
)

func rule(user, method string) string {
	return `{"type":"local","database":["all"],"user_name":["` + user + `"],"auth_method":"` + method + `","options":null,"error":null}`
}

func mapOf(system, role string) string {
	return `[{"map_name":"m","sys_name":"` + system + `","pg_username":"` + role + `","error":null}]`
}

func (w *world) rules(rules ...string) {
	w.logins = map[string]string{"/run/postgresql": loginsOf(rules...)}
}

// a second PostgreSQL of this server
func (w *world) second(rules ...string) {
	w.socket(pg5433, 5433)
	w.write("/proc/net/unix", "x\n"+unixSocket("/run/postgresql/.s.PGSQL.5432")+unixSocket(pg5433+"/.s.PGSQL.5433"))
	w.logins = map[string]string{pg5433: loginsOf(rules...)}
}

// Test 23: every way to another role counts, whatever db_user says.
func TestEveryWayToAnotherRole(t *testing.T) {
	// as clientb or as the superuser postgres, whoever gets there sees what is not an Odoo's
	clientb := func(w *world) {
		w.roles = map[string]string{"/run/postgresql clientb": reachesElse, "/run/postgresql acme": noDatabases, "/run/postgresql postgres": superuser}
		w.about = map[string]string{"else": aboutOther}
	}
	for what, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"trust for every role":     {func(w *world) { clientb(w); w.rules(trustForAll) }, "superuser"},
		"trust for one role":       {func(w *world) { clientb(w); w.rules(peerForAll, rule("clientb", "trust")) }, `"else"`},
		"trust for a group":        {func(w *world) { clientb(w); w.rules(peerForAll, rule("+staff", "trust")) }, `"else"`},
		"a map":                    {func(w *world) { clientb(w); w.rules(peerForAll, mapped); w.maps = mapOf("odoo", "clientb") }, `"else"`},
		"a map for all":            {func(w *world) { clientb(w); w.rules(mapped); w.maps = mapOf("odoo", "all") }, "superuser"},
		"a map with an expression": {func(w *world) { w.rules(mapped); w.maps = mapOf("/^(.*)$", "clientb") }, "regular expression"},
		"an expression as role":    {func(w *world) { w.rules(rule("/^c", "trust")) }, "regular expression"},
		"a method nobody knows":    {func(w *world) { w.rules(peerForAll, rule("all", "ldap")) }, "ldap"},
		"a line with a mistake": {func(w *world) {
			w.rules(peerForAll, `{"type":null,"database":null,"user_name":null,"auth_method":null,"options":null,"error":"invalid"}`)
		}, "mistake"},
		"an included file": {func(w *world) {
			w.rules(peerForAll, `{"type":"local","database":["all"],"user_name":["x"],"auth_method":"reject","options":null,"error":null,"file_name":"/etc/pg/more.conf"}`)
		}, "includes"},
		"written, not loaded": {func(w *world) {
			w.logins = map[string]string{"/run/postgresql": strings.Replace(loginsOf(peerForAll), `"stale":false`, `"stale":true`, 1)}
		}, "reload PostgreSQL"},
		"nobody answers":   {func(w *world) { w.logins = map[string]string{"/run/postgresql": ""} }, "who may log in"},
		"a second cluster": {func(w *world) { w.second(peerForAll); w.roles = map[string]string{pg5433 + " odoo": superuser} }, "superuser"},
		"a foreign server": {func(w *world) { w.about = map[string]string{"prod": `{"odoo":true,"empty":false,"foreign":"other"}`} }, `foreign server "other"`},
		"a role with an odd name": {func(w *world) {
			w.logins = map[string]string{"/run/postgresql": strings.Replace(loginsOf(trustForAll), `"name":"acme"`, `"name":"a'--"`, 1)}
		}, "name that cannot be asked about"},
		"a socket nobody can see": {func(w *world) {
			w.write("/proc/net/unix", "x\n"+unixSocket("/run/postgresql/.s.PGSQL.5432")+unixSocket("/tmp/.s.PGSQL.5432"))
			w.socket("/proc/1/root/tmp", 5432)
		}, "cannot be seen from here"},
	} {
		w := newWorld(t)
		c.change(w)
		w.refuses(what, c.want, argsOf())
		for _, call := range w.calls {
			if strings.Contains(call, "a'--") {
				t.Errorf("%s: an odd name went into a question: %s", what, call)
			}
		}
	}
}

// Case 0 of experiment 3, and what gives no other role: nothing to report.
func TestLoginsThatAreNone(t *testing.T) {
	for what, change := range map[string]func(*world){
		"as installed": func(w *world) {
			w.rules(rule("postgres", "peer"), peerForAll, rule("all", "scram-sha-256"), rule("all", "md5"), rule("all", "reject"))
		},
		"a map of another system user": func(w *world) { w.rules(peerForAll, mapped); w.maps = mapOf("other", "clientb") },
		"a role without databases": func(w *world) {
			w.rules(peerForAll, rule("acme", "trust"))
			w.roles = map[string]string{"/run/postgresql acme": noDatabases}
		},
		"a socket that is gone": func(w *world) {
			there := "x\n" + unixSocket("/run/postgresql/.s.PGSQL.5432")
			w.write("/proc/net/unix", there+unixSocket("/run/gone/.s.PGSQL.5999")+"x: 0 0 0 0 0 0 @/tmp/.s.PGSQL.1\n")
			run := w.s.run
			w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
				if name == "getent" && args[len(args)-1] == "postgres" { // it ends while the sockets are looked at
					w.write("/proc/net/unix", there)
				}
				return run(ctx, uid, name, args...)
			}
		},
	} {
		w := newWorld(t)
		change(w)
		if out := w.mustAllow(staging()); strings.Contains(out, "SHARED") {
			t.Errorf("%s: %s", what, out)
		}
	}
}

// A fake socket of the agent's or of an Odoo's user blocks nobody: it is shown.
func TestASocketOfAnOdooUser(t *testing.T) {
	w := newWorld(t)
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\n")
	w.socket("/srv/fake", 5999)
	w.write("/proc/net/unix", "x\n"+unixSocket("/run/postgresql/.s.PGSQL.5432")+unixSocket("/srv/fake/.s.PGSQL.5999"))
	w.users["postgres"] = "9999 postgres"
	w.refuses("the socket of the Odoo itself is not PostgreSQL's", "cannot be asked", argsOf())
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_host = db.example.com\ndb_name = prod\n")
	out, err := w.allow("no", argsOf())
	if err == nil || strings.Contains(err.Error(), "/srv/fake") || !strings.Contains(out+err.Error(), "db.example.com") {
		t.Errorf("%v\n%s", err, out)
	}
}

// Tests 24 and 26: what is reached has to be an Odoo's.
func TestADatabaseThatIsNoOdoos(t *testing.T) {
	outside := `{"found":true,"strong":false,"databases":[["else",true,true],["prod",true,true]]}`
	for what, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"the role reaches it": {func(w *world) { w.pg, w.about = outside, map[string]string{"else": aboutOther} }, `"else"`},
		"empty, but owned":    {func(w *world) { w.pg, w.about = outside, map[string]string{"else": aboutEmpty} }, `"else"`},
		"nobody can say":      {func(w *world) { w.pg, w.about = outside, map[string]string{"else": ""} }, `"else"`},
		"named in db_name": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod,accounting\n")
			w.pg = `{"found":true,"strong":false,"databases":[["accounting",true,true],["prod",true,true]]}`
			w.about = map[string]string{"accounting": aboutOther}
		}, `"accounting"`},
		"none is an Odoo's":             {func(w *world) { w.about = map[string]string{"prod": aboutOther} }, "is an Odoo's"},
		"a superuser with one database": {func(w *world) { w.pg = superuser }, "superuser"},
		"PostgreSQL does not answer":    {func(w *world) { w.pg = "" }, "cannot be asked"},
	} {
		w := newWorld(t)
		c.change(w)
		w.refuses(what, c.want, argsOf())
	}
	// Another Odoo's database that is reached is shown, and needs a person with the code, as before.
	w := newWorld(t)
	w.pg = outside
	if out := w.mustAllow(argsOf()); !strings.Contains(out, "SHARED") || !strings.Contains(out, `"else"`) {
		t.Error(out)
	}
	w.refuses("without a person", "always needs a person", append(staging(), "--accept-rules"))
}

// Test 32, and the open question of the empty databases that PostgreSQL itself makes.
func TestAnOpenDatabaseThatIsNoOdoos(t *testing.T) {
	const doors = `"doors":[["else",true,true],["postgres",true,true],["prod",true,true]]}`
	for what, c := range map[string]struct {
		databases, database, about string
		refused                    bool
	}{
		"empty, of an owner with an Odoo": {`["else",false,false,false,"b"],["b1",false,false,false,"b"]`, "else", aboutEmpty, false},
		"empty, of an owner without one":  {`["else",false,false,false,"c"]`, "else", aboutEmpty, true},
		"with a table":                    {`["else",false,false,false,"b"],["b1",false,false,false,"b"]`, "else", aboutOther, true},
		"postgres, empty":                 {`["else",false,false,false,"c"]`, "postgres", aboutEmpty, false},
		"postgres, not empty":             {`["else",false,false,false,"c"]`, "postgres", aboutOther, true},
	} {
		w := newWorld(t)
		w.pg = `{"found":true,"strong":false,"databases":[["prod",true,true,false,"odoo"],` + c.databases + `],` + doors
		w.about = map[string]string{c.database: c.about}
		w.inside = map[string]string{c.database: open}
		if c.refused {
			w.refuses(what, c.database, argsOf())
		} else if out := w.mustAllow(argsOf()); !strings.Contains(out, "SHARED") || !strings.Contains(out, c.database) {
			t.Errorf("%s: not shown:\n%s", what, out)
		}
	}
}

// socket makes a socket of PostgreSQL in a folder of the server.
func (w *world) socket(dir string, port int) {
	w.t.Helper()
	w.folder(dir, 0o755)
	if err := unix.Mknod(w.s.at(fmt.Sprintf("%s/.s.PGSQL.%d", dir, port)), unix.S_IFSOCK|0o777, 0); err != nil {
		w.t.Fatal(err)
	}
}

// The socket of the list has to be among those that listen: else nobody looked for other roles there.
func TestTheSocketOfTheListIsNotAmongThoseThatListen(t *testing.T) {
	w := newWorld(t)
	w.write("/proc/net/unix", "x\n")
	w.refuses("not found", "is not among those that listen", argsOf())
}

// The same database name on two PostgreSQL servers is two findings: the exception for one says nothing about the other.
func TestTheSameDatabaseOnTwoServers(t *testing.T) {
	w := newWorld(t)
	w.doors(`["accounting",true,true],["prod",true,true]`)
	w.about = map[string]string{"accounting": aboutOther}
	w.inside = map[string]string{"accounting": open}
	w.excuse()
	w.mustAllow(argsOf())
	w.second(peerForAll, rule("acme", "trust"))
	w.logins["/run/postgresql"] = loginsOf(peerForAll)
	w.roles = map[string]string{pg5433 + " odoo": noDatabases, pg5433 + " acme": `{"found":true,"databases":[],"doors":[["accounting",true,true]]}`}
	if got := w.checked(); got["result"][0] != "refused" || !strings.Contains(got["reason"][0], pg5433) {
		t.Error(got)
	}
}

// A neighbour replaces the socket he made by a link to the real one: it is not PostgreSQL's, whatever it leads to,
// and the server behind it is not judged again under his name.
func TestALinkToTheSocketOfPostgreSQL(t *testing.T) {
	w := newWorld(t)
	w.folder("/srv/b", 0o755)
	os.Symlink(w.s.at("/run/postgresql/.s.PGSQL.5432"), w.s.at("/srv/b/.s.PGSQL.5432"))
	w.write("/proc/net/unix", "x\n"+unixSocket("/run/postgresql/.s.PGSQL.5432")+unixSocket("/srv/b/.s.PGSQL.5432"))
	w.users["shiso-agent"] = "9998 shiso-agent" // else what is this test's user's is only shown
	w.refuses("a link", "is not a socket", argsOf())
	for _, call := range w.calls {
		if strings.Contains(call, "-h /srv/b") {
			t.Error("asked:", call)
		}
	}
}

// A folder that anybody can change is not asked either.
func TestASocketInAFolderThatAnybodyCanChange(t *testing.T) {
	w := newWorld(t)
	w.socket("/srv/pg2", 5433)
	os.Chmod(w.s.at("/srv/pg2"), 0o777)
	w.write("/proc/net/unix", "x\n"+unixSocket("/run/postgresql/.s.PGSQL.5432")+unixSocket("/srv/pg2/.s.PGSQL.5433"))
	w.users["shiso-agent"] = "9998 shiso-agent" // else what is this test's user's is only shown
	w.refuses("open folder", "anybody can change", argsOf())
}

// A login for a foreign server does not turn "no Odoo" into something that an exception can allow.
func TestNoDatabaseIsAnOdoosAndOneKeepsAForeignLogin(t *testing.T) {
	w := newWorld(t)
	w.about = map[string]string{"prod": `{"odoo":false,"empty":false,"foreign":"other"}`}
	w.refuses("no Odoo", "none of the databases", argsOf())
}
