//go:build realhost

package jobs

// What everybody may do in the databases of a real PostgreSQL. It needs root and a server whose socket folder nobody else
// can change (PG_SOCKET, or that of the server of host_test.go), and leaves nothing behind.

import (
	"cmp"
	"os"
	"os/user"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestServer0WhatEverybodyMayDo(t *testing.T) {
	who, err := user.Lookup("postgres")
	if err != nil {
		t.Fatal(err)
	}
	postgres, _ := strconv.Atoi(who.Uid)
	s := server{root: "/", run: run, now: time.Now, limit: time.Minute}
	set := odooSettings{Socket: cmp.Or(os.Getenv("PG_SOCKET"), "/run/postgresql"), Port: 5432, Role: "shiso_a", Databases: []string{"shiso_a"}}
	as := func(role, database, sql string) (string, error) {
		t.Helper()
		place := "dbname='" + strings.NewReplacer(`\`, `\\`, `'`, `\'`).Replace(database) + "'"
		out, err := run(t.Context(), postgres, "psql", "-XAtqw", "-v", "ON_ERROR_STOP=1", "-h", set.Socket, "-d", place, "-c", "SET ROLE "+role, "-c", sql)
		return strings.TrimSpace(out), err
	}
	do := func(role, database string, sql ...string) {
		t.Helper()
		for _, q := range sql {
			if out, err := as(role, database, q); err != nil {
				t.Fatalf("%s: %v %s", q, err, out)
			}
		}
	}
	if out, _ := as("postgres", "postgres", "SELECT version()"); out != "" {
		t.Log(out)
	}
	// The names are a neighbour's to choose. psql takes the last two for addresses of another server.
	odd := []string{`a"b'c\d e`, "host=/tmp/nowhere dbname=x", "postgresql://nowhere/x"}
	const spaced = "shiso a-b.c" // lines are given for it, and it needs its quotes
	quoted := func(name string) string { return `"` + strings.ReplaceAll(name, `"`, `""`) + `"` }
	drop := func() {
		as("postgres", "postgres", "ALTER DATABASE shiso_t IS_TEMPLATE false")
		for _, name := range append([]string{"shiso_a", "shiso_b", "shiso_t", "shiso_x", spaced}, odd...) {
			as("postgres", "postgres", "DROP DATABASE IF EXISTS "+quoted(name))
		}
		as("postgres", "postgres", "DROP SCHEMA IF EXISTS shiso_trap CASCADE")
		as("postgres", "postgres", "DROP OPERATOR IF EXISTS public.= (oid, regclass); DROP FUNCTION IF EXISTS public.shiso_same(oid, regclass)")
		as("postgres", "postgres", "DROP ROLE IF EXISTS shiso_a; DROP ROLE IF EXISTS shiso_b; DROP ROLE IF EXISTS shiso_c")
	}
	// The first DROP DATABASE writes out the files of all databases that were made before it. On a slow disk that takes
	// longer than run lets a program take.
	do("postgres", "postgres", "ALTER SYSTEM SET fsync = off", "SELECT pg_reload_conf()")
	defer do("postgres", "postgres", "ALTER SYSTEM RESET fsync", "SELECT pg_reload_conf()")
	drop()
	defer drop()
	do("postgres", "postgres", "CREATE ROLE shiso_a LOGIN", "CREATE ROLE shiso_b LOGIN", "CREATE DATABASE shiso_a OWNER shiso_a TEMPLATE template0", "CREATE DATABASE shiso_b OWNER shiso_b TEMPLATE template0")
	for _, name := range []string{"shiso_a", "shiso_b"} { // each is an Odoo's
		do(name, name, "CREATE TABLE public.ir_module_module (id int)")
	}

	// open is what the look says of these databases, with the lines that close each.
	open := func() (names string, lines map[string]string) {
		t.Helper()
		l := List{Name: "a", Service: "systemd:a.service", Role: set.Role, Socket: set.Socket, Port: set.Port}
		outside, err := s.readDatabases(t.Context(), &l, set, accountOf{name: "shiso_a", uid: "4041"}, false)
		if err != nil {
			t.Fatal(err)
		}
		lines = map[string]string{}
		var all []string
		for _, r := range outside {
			name, is := strings.CutPrefix(r.what, "database:")
			if !is {
				t.Fatalf("%v", outside)
			}
			for _, o := range append([]string{spaced}, odd...) { // SHISO gets a number, and the lines on the server say what it stands for
				if shown, line := calledLike(o); shown == name && strings.Contains(r.lines, line) {
					name = o
				}
			}
			all = append(all, name)
			lines[name] = r.lines
			if given := strings.Contains(r.lines, `\connect `); given == slices.Contains(odd, name) {
				t.Errorf("%s: lines are given: %v: %s", name, given, r.text)
			}
		}
		return strings.Join(all, ","), lines
	}
	is := func(what, want string) map[string]string {
		t.Helper()
		got, lines := open()
		if got != want {
			t.Errorf("%s: open are %q, want %q", what, got, want)
		}
		return lines
	}
	// paste gives psql the whole block, as it is printed.
	paste := func(block string) {
		t.Helper()
		file, err := os.CreateTemp("", "shiso-lines-*.sql")
		if err != nil {
			t.Fatal(err)
		}
		defer os.Remove(file.Name())
		if _, err := file.WriteString(block + "\n"); err != nil || file.Chmod(0o644) != nil || file.Close() != nil {
			t.Fatal("the lines cannot be written", err)
		}
		out, err := run(t.Context(), postgres, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-h", set.Socket, "-d", "postgres", "-f", file.Name())
		if err != nil || strings.Contains(out, "not connected") {
			t.Fatalf("%v %s\n%s", err, out, block)
		}
	}
	closeAll := func() { // as the administrator does it
		t.Helper()
		_, lines := open()
		for name, block := range lines {
			if slices.Contains(odd, name) {
				do("postgres", name, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")
				continue
			}
			paste(block)
		}
	}

	// Up to version 14 this is so by itself.
	old := false
	if out, _ := as("postgres", "shiso_a", "SELECT current_setting('server_version_num')::int < 150000"); out == "t" {
		old = true
		is("a new server", "postgres,shiso_a,shiso_b,template1")
		closeAll()
		do("shiso_a", "shiso_a", "CREATE TABLE still_works (id int)") // Odoo makes tables with every module
	}
	is("nothing is open", "")
	// "postgres" as PostgreSQL makes it is empty, and shown when it is open; with a table of somebody's it is refused.
	refusedFor := func() bool {
		l := List{Name: "a", Service: "systemd:a.service", Role: set.Role, Socket: set.Socket, Port: set.Port}
		outside, err := s.readDatabases(t.Context(), &l, set, accountOf{name: "shiso_a", uid: "4041"}, false)
		if err != nil || len(outside) != 1 {
			t.Fatal(err, outside)
		}
		return outside[0].beyond != nil
	}
	do("postgres", "postgres", "GRANT CREATE ON SCHEMA public TO PUBLIC")
	if refusedFor() {
		t.Error("an empty postgres is refused")
	}
	do("postgres", "postgres", "CREATE TABLE public.shiso_kept (id int)")
	if !refusedFor() {
		t.Error("a postgres with a table is not refused")
	}
	do("postgres", "postgres", "DROP TABLE public.shiso_kept")
	// A database is empty only when no role owns anything in it, whatever kind of object it is.
	empty := func(database string) bool {
		t.Helper()
		a, err := s.about(t.Context(), postgres, set, database)
		if err != nil {
			t.Fatal(err)
		}
		return a.Empty
	}
	do("postgres", "postgres", "CREATE DATABASE shiso_x OWNER shiso_b")
	for _, database := range []string{"postgres", "template1", "shiso_x"} {
		if !empty(database) {
			t.Errorf("%s as PostgreSQL makes it is not empty", database)
		}
	}
	do("postgres", "postgres", "DROP DATABASE shiso_x")
	for kind, object := range map[string]string{"DOMAIN": "shiso_d AS int", "TYPE": "shiso_e AS ENUM ('a')"} {
		do("shiso_b", "postgres", "CREATE "+kind+" public."+object)
		if empty("postgres") || !refusedFor() {
			t.Errorf("a postgres with a %s of a role is taken for empty", kind)
		}
		do("postgres", "postgres", "DROP "+kind+" public."+strings.Fields(object)[0])
	}
	do("postgres", "postgres", "REVOKE CREATE ON SCHEMA public FROM PUBLIC")
	// Whoever made his Odoo's role a superuser comes in everywhere, and would run what our role leaves there.
	do("postgres", "postgres", "GRANT CREATE ON SCHEMA public TO PUBLIC", "ALTER ROLE shiso_b SUPERUSER")
	is("the neighbour is a superuser", "postgres")
	do("postgres", "postgres", "REVOKE CREATE ON SCHEMA public FROM PUBLIC", "ALTER ROLE shiso_b NOSUPERUSER")
	do("shiso_b", "shiso_b", "CREATE SCHEMA more", "CREATE TABLE more.salary (id serial, amount int)", "CREATE VIEW more.seen AS SELECT 1 AS one")
	do("postgres", "postgres", "GRANT CONNECT ON DATABASE shiso_a, shiso_b TO PUBLIC")
	is("only the way in is open", "")
	for _, c := range [][3]string{
		{"shiso_a", "CREATE ON SCHEMA public", "shiso_a"}, {"shiso_b", "CREATE ON SCHEMA public", "shiso_b"}, {"postgres", "CREATE ON SCHEMA public", "postgres"},
		{"shiso_a", "CREATE ON DATABASE shiso_a", "shiso_a"}, {"shiso_b", "CREATE ON SCHEMA more", "shiso_b"},
		{"shiso_b", "SELECT ON more.salary", "shiso_b"}, {"shiso_b", "INSERT, UPDATE ON more.salary", "shiso_b"}, {"shiso_b", "SELECT (amount) ON more.salary", "shiso_b"},
		{"shiso_b", "SELECT ON more.seen", "shiso_b"}, {"shiso_b", "USAGE ON SEQUENCE more.salary_id_seq", "shiso_b"}, {"shiso_b", "SELECT ON pg_catalog.pg_authid", "shiso_b"},
		{"shiso_a", "INSERT ON pg_catalog.pg_proc", "shiso_a"},
	} {
		do("postgres", c[0], "GRANT "+c[1]+" TO PUBLIC")
		is(c[0]+": "+c[1], c[2])
		if c[0] != "postgres" && c[1] == "CREATE ON SCHEMA public" { // one of ours matters while somebody else can come, another one while we can
			do("postgres", "postgres", "REVOKE CONNECT ON DATABASE "+c[0]+" FROM PUBLIC")
			is(c[1]+", and nobody can connect", "")
			do("postgres", "postgres", "GRANT CONNECT ON DATABASE "+c[0]+" TO PUBLIC")
		}
		closeAll()
		do("postgres", "postgres", "GRANT CONNECT ON DATABASE shiso_a, shiso_b TO PUBLIC")
		is(c[1]+", taken back", "") // by its own line, and not only by the closed door
	}
	if out, err := as("shiso_a", "shiso_a", "SELECT count(*) FROM pg_proc WHERE false"); err != nil {
		t.Errorf("a line took more than was given: %v %s", err, out)
	}
	// An extension gives everybody a right on its own tables, which hold nothing of the client's.
	do("postgres", "shiso_b", "CREATE EXTENSION pg_stat_statements")
	is("an extension", "")

	// The look changes nothing, and the server ends a question by itself when psql is gone.
	var kept []string
	if err := s.ask(t.Context(), postgres, set, "shiso_a", "SELECT json_build_array(current_setting('transaction_read_only'), current_setting('statement_timeout'))", &kept); err != nil || strings.Join(kept, " ") != "on 30s" {
		t.Errorf("%v %v", kept, err)
	}

	// Odd names: asked in their own database, and closed with the lines that are said, or by hand where none are.
	for _, name := range append([]string{spaced}, odd...) {
		do("postgres", "postgres", "CREATE DATABASE "+quoted(name)+" OWNER shiso_b TEMPLATE template0")
		do("postgres", name, "GRANT CREATE ON SCHEMA public TO PUBLIC")
		is(name, name)
		closeAll()
		is(name+", closed", "")
	}

	// Another client's functions and settings: the look is a superuser, and runs none of them.
	do("postgres", "postgres", "ALTER DATABASE shiso_b SET search_path = public, pg_catalog", "CREATE SCHEMA shiso_trap", "GRANT USAGE ON SCHEMA shiso_trap TO PUBLIC")
	for _, name := range []string{"postgres", "shiso_b"} {
		if name != "postgres" {
			do("postgres", name, "CREATE SCHEMA shiso_trap")
		}
		do("postgres", name, "CREATE SEQUENCE shiso_trap.runs",
			"CREATE FUNCTION public.shiso_same(oid, regclass) RETURNS boolean LANGUAGE sql AS $$ SELECT nextval('shiso_trap.runs') > 0 $$",
			"CREATE OPERATOR public.= (LEFTARG = oid, RIGHTARG = regclass, FUNCTION = public.shiso_same)")
	}
	runs := func() string {
		a, _ := as("postgres", "postgres", "SELECT is_called FROM shiso_trap.runs")
		b, _ := as("postgres", "shiso_b", "SELECT is_called FROM shiso_trap.runs")
		return a + b
	}
	do("postgres", "shiso_b", "GRANT SELECT ON more.salary TO PUBLIC")
	is("with functions of somebody else", "shiso_b")
	if got := runs(); got != "ff" {
		t.Errorf("a function of somebody else ran: %s", got)
	}
	do("postgres", "shiso_b", everybodyQuery) // the trap is one: without ask they run
	do("postgres", "postgres", strings.Replace(roleQuery, "%s", "shiso_a", 1))
	if got := runs(); got != "tt" {
		t.Errorf("the trap catches nothing: %s", got)
	}
	// reaches are the databases that the role owns, was given something in, or can copy.
	reaches := func(role string) string {
		t.Helper()
		set := set
		set.Role = role
		pg, err := s.databasesOf(t.Context(), set, accountOf{name: role, uid: "4041"})
		if err != nil || !pg.found {
			t.Fatal(pg, err)
		}
		var all []string
		for _, d := range pg.databases {
			if d.reached && strings.HasPrefix(d.name, "shiso_") {
				all = append(all, d.name)
			}
		}
		return strings.Join(all, ",")
	}
	// A client's database that was marked as a template: it is asked like any other, its lines leave its owner in, and a
	// role that may create databases copies it, even with the door closed.
	do("postgres", "postgres", "CREATE DATABASE shiso_t OWNER shiso_b TEMPLATE template0", "ALTER DATABASE shiso_t IS_TEMPLATE true")
	do("postgres", "shiso_t", "GRANT CREATE ON SCHEMA public TO PUBLIC", "REVOKE SELECT ON ALL TABLES IN SCHEMA public FROM PUBLIC")
	do("postgres", "shiso_b", "REVOKE SELECT ON more.salary FROM PUBLIC")
	is("a template that somebody made", "shiso_t")
	closeAll()
	is("a template, closed", "")
	do("shiso_b", "shiso_t", "CREATE TABLE still_works (id int)")
	if got := reaches("shiso_a"); got != "shiso_a" {
		t.Errorf("a role that may create no database reaches %s", got)
	}
	do("postgres", "postgres", "ALTER ROLE shiso_a CREATEDB")
	if got := reaches("shiso_a"); got != "shiso_a,shiso_t" {
		t.Errorf("a role that may create databases reaches %s", got)
	}
	do("shiso_a", "postgres", "CREATE DATABASE shiso_x TEMPLATE shiso_t", "DROP DATABASE shiso_x") // it is so
	do("postgres", "postgres", "ALTER ROLE shiso_a NOCREATEDB", "CREATE ROLE shiso_c CREATEDB", "GRANT shiso_c TO shiso_a")
	if got := reaches("shiso_a"); got != "shiso_a,shiso_t" {
		t.Errorf("a member of a role that may create databases reaches %s", got)
	}
	do("postgres", "postgres", "ALTER DATABASE shiso_t IS_TEMPLATE false", "DROP DATABASE shiso_t")
	// Who comes in to us is said where he is looked at: a role that is a member of ours, that can make itself one (up to
	// version 15), or that was given a right by its name.
	for _, c := range [][3]string{
		{"", "", "shiso_b"},
		{"GRANT shiso_a TO shiso_b", "REVOKE shiso_a FROM shiso_b", "shiso_a,shiso_b"},
		{"ALTER ROLE shiso_b CREATEROLE", "ALTER ROLE shiso_b NOCREATEROLE", "shiso_a,shiso_b"},
		{"GRANT CREATE ON SCHEMA public TO shiso_b", "REVOKE CREATE ON SCHEMA public FROM shiso_b", "shiso_a,shiso_b"},
	} {
		if c[0] != "" {
			do("postgres", "shiso_a", c[0])
		}
		if got := reaches("shiso_b"); got != c[2] {
			t.Errorf("the neighbour, %s: reaches %s, want %s", c[0], got, c[2])
		}
		if c[1] != "" {
			do("postgres", "shiso_a", c[1])
		}
	}
	// Somebody renames a database and does not end the transaction: whoever connects waits, without any limit.
	held := make(chan error, 1)
	go func() {
		_, err := run(t.Context(), postgres, "psql", "-XAtqw", "-h", set.Socket, "-d", "postgres", "-c", "BEGIN", "-c", "ALTER DATABASE shiso_b RENAME TO shiso_b9", "-c", "SELECT pg_sleep(8)", "-c", "ROLLBACK")
		held <- err
	}()
	time.Sleep(2 * time.Second)
	l, began := List{Name: "a", Service: "systemd:a.service"}, time.Now()
	outside, err := s.readDatabases(t.Context(), &l, set, accountOf{name: "shiso_a", uid: "4041"}, false)
	if took := time.Since(began); err != nil || took > 4*time.Second || len(outside) != 1 || outside[0].what != "database:shiso_b" || !strings.Contains(outside[0].text, "look again") {
		t.Errorf("a database that is being renamed: after %v: %v %v", took, err, outside)
	}
	if waiting, _ := as("postgres", "postgres", "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"); waiting != "0" {
		t.Errorf("%s connections wait", waiting)
	}
	if err := <-held; err != nil {
		t.Error(err)
	}
	is("after it", "")
	if old {
		do("postgres", "postgres", "GRANT CREATE ON SCHEMA public TO PUBLIC")
		do("postgres", "template1", "GRANT CREATE ON SCHEMA public TO PUBLIC")
	}
}
