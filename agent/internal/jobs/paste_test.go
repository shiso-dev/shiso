package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"
)

// openWith is a fake answer of an open database whose lines hold these names.
func openWith(names ...string) string {
	b, _ := json.Marshal(names)
	return `{"create":true,"tables":0,"owner":"c","lines":"REVOKE CREATE ON SCHEMA public FROM PUBLIC;","names":` + string(b) + `}`
}

// Lines are given only when each name in them is plain, whether it is the database's or one that stands in the commands.
func TestOnlyPlainNamesGiveLines(t *testing.T) {
	for _, name := range []string{"a$(x)", "a`x`", `a\"; x #`, "a;x", "a|x", "a&x", "a>x", "a'x", `a"x`, `a\x`, "a!x", "a:x", "a/x", "a=x", "a(x)", "a*", "-a", " a", "a ", "é", "a\nb"} {
		for what, in := range map[string][2]string{"database": {name, openWith()}, "name in the lines": {"else", openWith("public", name)}} {
			w := newWorld(t)
			asked, _ := json.Marshal(in[0])
			w.doors(`[` + string(asked) + `,true,true]`)
			w.rest = in[1]
			out := w.mustAllow(argsOf())
			if strings.Contains(out, `\connect`) || strings.Contains(out, "REVOKE") || !strings.Contains(out, "No lines are given") {
				t.Errorf("%s %q:\n%s", what, name, out)
			}
		}
	}
	w := newWorld(t)
	w.doors(`["a b-c.d_1",true,true]`)
	w.rest = openWith("public", "Some Table", "o-1.x", "_y")
	if out := w.mustAllow(argsOf()); !strings.Contains(out, `\connect "dbname='a b-c.d_1' `) {
		t.Errorf("%s", out)
	}
}

// Each block connects to its server, runs its commands only there, in one transaction, and leaves for postgres. Each
// command of psql ends itself, so a terminal that hands over the whole paste at once works too.
func TestABlockOfLines(t *testing.T) {
	w := newWorld(t)
	w.doors(`["else",true,true]`)
	w.inside = map[string]string{"else": openWith("public")}
	const want = `    -- In psql, as the user postgres, which PostgreSQL runs as here. Its administrator closes it with these lines:
    \connect "dbname='else' host='/run/postgresql' port='5432'" \\
    \set here false \\
    SELECT pg_catalog.current_database() OPERATOR(pg_catalog.=) 'else' AND pg_catalog.current_setting('port') OPERATOR(pg_catalog.=) '5432' AS here \gset \\
    \if :here \\
    BEGIN;
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
    COMMIT;
    \else \\
    \echo not connected to this database, nothing changed \\
    \endif \\
    \connect "dbname='postgres' host='/run/postgresql' port='5432'" \\
`
	if out := w.mustAllow(argsOf()); !strings.Contains(out, want) {
		t.Errorf("%s", out)
	}
}

// A socket folder that is not a plain path gives no lines.
func TestAFolderThatIsNotPlainGivesNoLines(t *testing.T) {
	for _, folder := range []string{"/run/a b", "/run/$(x)", "/run/a'b", "/run/a+b", "/run/-a/..", "postgres.example.org"} {
		w := newWorld(t)
		w.inside = map[string]string{"else": openWith("public")}
		pg := cluster{owner: os.Getuid(), doors: []doorOf{{name: "else", ours: true, others: true}}}
		open := w.s.openToAll(t.Context(), pg, odooSettings{Socket: folder, Port: 5432}, &List{})
		if len(open) != 1 || strings.Contains(open[0].lines, `\connect`) || !strings.Contains(open[0].text, "No lines are given") {
			t.Errorf("%s: %+v", folder, open)
		}
	}
}

// The owner of a database can write what psql says about it. Only the text about postgres stands in a sentence.
func TestAnErrorTextOfPsqlIsGivenForPostgresOnly(t *testing.T) {
	for name, said := range map[string]bool{`x"; ALTER ROLE evil SUPERUSER; --`: false, "DROP TABLE x": false, "else": false, "postgres": true} {
		w := newWorld(t)
		run := w.s.run
		w.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
			if program == "psql" && strings.HasPrefix(args[len(args)-3], "dbname='"+name+"'") {
				return "", errors.New(`database "` + name + `" is not currently accepting connections`)
			}
			return run(ctx, uid, program, args...)
		}
		err := w.s.ask(t.Context(), w.s.uid, odooSettings{Socket: "/run/postgresql", Port: 5432}, name, aboutQuery, &aboutDB{})
		if err == nil || strings.Contains(err.Error(), name) != said || !said && err.Error() != "the database gave no answer" {
			t.Errorf("%s: %v", name, err)
		}
		asked, _ := json.Marshal(name)
		w.doors(`[` + string(asked) + `,true,true]`)
		refusal, _ := w.databases("no", "allow", "--environment", "41", "--unit", odoo)
		if strings.Contains(refusal, "accepting connections") != said {
			t.Errorf("%s:\n%s", name, refusal)
		}
	}
}

// The first comment names the user that PostgreSQL runs as on this server, which the yes for it says.
func TestTheLinesNameTheUserOfPostgres(t *testing.T) {
	w := newWorld(t)
	w.users["pgsql"] = w.users["postgres"]
	delete(w.users, "postgres")
	y := yesFor(signerA)
	y.Postgres = "pgsql"
	w.write(yesPath, y.text())
	w.doors(`["else",true,true]`)
	w.inside = map[string]string{"else": openWith("public")}
	if out := w.mustAllow(argsOf()); !strings.Contains(out, "-- In psql, as the user pgsql, which PostgreSQL runs as here. ") {
		t.Errorf("%s", out)
	}
}
