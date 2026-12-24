//go:build realhost

package jobs

// What everybody may do in the databases of a real PostgreSQL. It needs root and a server whose socket folder nobody else
// can change (PG_SOCKET, or that of the server of host_test.go), and leaves nothing behind.

import (
	"cmp"
	"os"
	"os/user"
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
	quoted := func(name string) string { return `"` + strings.ReplaceAll(name, `"`, `""`) + `"` }
	drop := func() {
		for _, name := range append([]string{"shiso_a", "shiso_b"}, odd...) {
			as("postgres", "postgres", "DROP DATABASE IF EXISTS "+quoted(name))
		}
		as("postgres", "postgres", "DROP SCHEMA IF EXISTS shiso_trap CASCADE")
		as("postgres", "postgres", "DROP OPERATOR IF EXISTS public.= (oid, regclass); DROP FUNCTION IF EXISTS public.shiso_same(oid, regclass)")
		as("postgres", "postgres", "DROP ROLE IF EXISTS shiso_a; DROP ROLE IF EXISTS shiso_b")
	}
	drop()
	defer drop()
	do("postgres", "postgres", "CREATE ROLE shiso_a LOGIN", "CREATE ROLE shiso_b LOGIN", "CREATE DATABASE shiso_a OWNER shiso_a TEMPLATE template0", "CREATE DATABASE shiso_b OWNER shiso_b TEMPLATE template0")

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
			all = append(all, name)
			_, lines[name], _ = strings.Cut(r.text, "connected to this database: ")
			lines[name] = strings.TrimSuffix(lines[name], " And so for each other table.")
			if lines[name] == "" {
				t.Errorf("no lines: %s", r.text)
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
	closeAll := func() { // as the administrator does it
		t.Helper()
		_, lines := open()
		for name, sql := range lines {
			do("postgres", name, sql)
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

	// Odd names: asked in their own database, and closed with the lines that are said.
	for _, name := range odd {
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
	if old {
		do("postgres", "postgres", "GRANT CREATE ON SCHEMA public TO PUBLIC")
		do("postgres", "template1", "GRANT CREATE ON SCHEMA public TO PUBLIC")
	}
}
