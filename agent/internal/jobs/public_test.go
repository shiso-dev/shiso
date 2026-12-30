package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
)

// doors are the databases of the server: the name, whether our role may connect, and whether another one may.
func (w *world) doors(all string) {
	w.pg = `{"found":true,"strong":false,"databases":[["else",false,false],["prod",true,true],["theirs",true,false]],"doors":[` + all + `]}`
}

const (
	closed   = `{"create":false,"tables":0,"lines":"REVOKE x;"}`
	open     = `{"create":true,"tables":0,"lines":"REVOKE CREATE ON SCHEMA public FROM PUBLIC;"}`
	readable = `{"create":false,"tables":7,"lines":"REVOKE SELECT ON public.salary FROM PUBLIC;"}`
)

// A database that is open to every role is a way between two environments. Whether it is one is asked inside it.
func TestADatabaseThatIsOpenToAll(t *testing.T) {
	const everywhere = `["else",true,true],["postgres",true,true],["prod",true,true],["template1",true,true],["theirs",true,true]`
	for what, c := range map[string]struct {
		doors, in, answer string
		shared, asked     []string // asked: nil is not looked at
	}{
		"nothing is open":            {everywhere, "", "", nil, []string{"else", "postgres", "prod", "template1"}}, // theirs is reached anyway
		"another one, to create":     {everywhere, "else", open, []string{"else"}, nil},
		"another one, to read":       {everywhere, "else", readable, []string{"else"}, nil},
		"its own":                    {everywhere, "prod", open, []string{"prod"}, nil},
		"the one all connect to":     {everywhere, "postgres", open, []string{"postgres"}, nil},
		"no answer":                  {everywhere, "else", "", []string{"else"}, nil},
		"not understood":             {everywhere, "else", "x", []string{"else"}, nil},
		"a warning before it":        {everywhere, "else", "WARNING:  database \"else\" has a collation version mismatch\nHINT:  x\n" + closed, nil, nil},
		"ours may not connect":       {`["else",false,true],["postgres",false,true]`, "else", open, nil, []string{}},
		"nobody else can":            {`["else",true,false],["postgres",true,false],["prod",true,false]`, "prod", open, nil, []string{"else"}},
		"nobody else, and not to it": {`["else",true,false]`, "else", readable, []string{"else"}, nil},
		// Connecting would wait for that lock before any limit of the question counts.
		"it is being renamed":        {`["else",true,true,true],["postgres",true,true,false],["prod",true,true,false]`, "else", closed, []string{"else"}, []string{"postgres", "prod"}},
		"its own is being copied":    {`["else",true,true,false],["postgres",true,true,false],["prod",true,true,true]`, "prod", closed, []string{"prod"}, []string{"else", "postgres"}},
		"ours may not, and it is so": {`["else",false,true,true]`, "else", closed, nil, []string{}},
	} {
		w := newWorld(t)
		w.doors(c.doors)
		if c.in != "" {
			w.inside = map[string]string{c.in: c.answer}
		}
		w.calls = nil
		out, err := w.allow("yes", argsOf())
		if refused := c.in != "" && c.shared != nil && (c.answer == "" || c.answer == "x") || strings.HasSuffix(what, "renamed") || what == "its own is being copied"; refused != (err != nil) {
			t.Errorf("%s: %v", what, err)
		}
		if err != nil {
			out = err.Error()
		}
		want := append([]string{"theirs"}, c.shared...)
		if err != nil {
			want = c.shared
		}
		for _, name := range []string{"else", "postgres", "prod", "template1", "theirs"} {
			if got := strings.Contains(out, fmt.Sprintf("database %q", name)); got != slices.Contains(want, name) {
				t.Errorf("%s: %s is said: %v\n%s", what, name, got, out)
			}
		}
		if c.asked != nil && !slices.Equal(w.asked, c.asked) {
			t.Errorf("%s: asked %q", what, w.asked)
		}
	}
	// What is said, and that it counts.
	w := newWorld(t)
	w.doors(everywhere)
	w.inside = map[string]string{"else": `{"create":true,"tables":7,"owner":"client-b","lines":"REVOKE a; REVOKE b;"}`}
	const said = `the database "else" is open: whoever can log in to this PostgreSQL may create things in it that others then run and has a right on 7 of its tables. ` +
		`Once it is closed, only its owner "client-b" and roles with rights of their own can use it: first see that the Odoo of this database is one of them.`
	const lines = "-- In psql, as the user that PostgreSQL runs as, mostly postgres. Its administrator closes it with these lines:\n    \\connect \"dbname='else' host='/run/postgresql' port='5432'\" \\\\\n" +
		"    \\set here false \\\\\n    SELECT pg_catalog.current_database() OPERATOR(pg_catalog.=) 'else' AND pg_catalog.current_setting('port') OPERATOR(pg_catalog.=) '5432' AS here \\gset \\\\\n" +
		"    \\if :here \\\\\n    BEGIN;\n    REVOKE a; REVOKE b;\n    -- And so for each other table.\n    COMMIT;\n    \\else \\\\"
	if out := w.mustAllow(argsOf()); !strings.Contains(out, "  "+said+"\n    "+lines+"\n") {
		t.Errorf("%s", out)
	}
	w.pg = strings.Replace(w.pg, `["theirs",true,false]`, `["theirs",false,false]`, 1)
	w.refuses("without a person", said, staging())
	if got := w.checked(); fmt.Sprint(got["shared"], got["shared_text"]) != "[database:else] ["+said+" Its administrator finds the lines for this on the server, after a new look at the setup in SHISO: sudo shiso-agent job last]" {
		t.Errorf("%v", got)
	}
}

// Lines with a letter that a screen or SHISO shows as another one would close another database.
func TestLinesThatCannotBeCopied(t *testing.T) {
	for _, odd := range []string{"\u00a0", "\n", "\u202e", "\u200b", "\x1b"} {
		w := allowed(t)
		w.doors(`["else",true,true]`)
		lines, _ := json.Marshal(`REVOKE CREATE ON SCHEMA "a` + odd + `b" FROM PUBLIC;`)
		name, _ := json.Marshal("a" + odd + "b")
		w.inside = map[string]string{"else": `{"create":true,"tables":2,"lines":` + string(lines) + `,"names":[` + string(name) + `]}`}
		got := strings.Join(w.checked()["shared_text"], "|")
		if !strings.Contains(got, `the database "else" is open`) || strings.Contains(got, "REVOKE") || strings.Contains(got, "each other table") || !strings.Contains(got, "cannot be shown") {
			t.Errorf("%q: %s", odd, got)
		}
	}
}

// PostgreSQL lets every role that may create databases copy a template, whoever owns it and whoever may connect to it.
func TestATemplateThatSomebodyMade(t *testing.T) {
	w := newWorld(t)
	w.write("/etc/odoo/odoo.conf", "[options]\nadmin_passwd = planted-secret\n")
	w.pg = `{"found":true,"strong":false,"databases":[["mould",true,true,true],["prod",true,true,false]]}`
	if out := w.mustAllow(argsOf()); !slices.Equal(w.list().Databases, []string{"prod"}) || !strings.Contains(out, `"mould"`) {
		t.Errorf("Odoo does not serve a template: %q\n%s", w.list().Databases, out)
	}
}

// A neighbour can have more databases than anybody can ask or name, or one that does not answer.
func TestManyOpenDatabases(t *testing.T) {
	var many []string
	for i := range 3000 {
		many = append(many, fmt.Sprintf(`["%s%04d",true,true]`, strings.Repeat("<", 59), i))
	}
	w := allowed(t)
	w.doors(strings.Join(many, ","))
	w.rest = `{"create":true,"tables":7,"owner":"` + strings.Repeat("<", 63) + `","lines":"` + strings.Repeat("<", 600) + `"}`
	got := w.checked()
	if got["result"][0] != "refused" || !strings.Contains(got["reason"][0], "more databases than can be asked") {
		t.Errorf("%.600v", got)
	}

	w = allowed(t)
	w.doors(strings.Join(many, ","))
	w.s.limit = time.Second
	run := w.s.run
	w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		if name == "psql" && !strings.Contains(args[len(args)-1], "pg_roles") {
			<-ctx.Done()
			return "", errors.New("signal: killed")
		}
		return run(ctx, uid, name, args...)
	}
	if got := w.checked(); got["result"][0] != "refused" || !strings.Contains(got["reason"][0], "cannot be judged") && !strings.Contains(got["reason"][0], "nobody can say") {
		t.Errorf("%.600v", got)
	}
}

// The question goes to the database that was meant, whatever its name is, and to PostgreSQL's own functions.
func TestThePlaceOfAQuestion(t *testing.T) {
	w := newWorld(t)
	for name, want := range map[string]string{
		"prod":                    `dbname='prod' options='-c client_encoding=UTF8 -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=30s'`,
		"host=/tmp/x user=y":      `dbname='host=/tmp/x user=y' options='-c client_encoding=UTF8 -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=30s'`,
		`a' host='/tmp/x`:         `dbname='a\' host=\'/tmp/x' options='-c client_encoding=UTF8 -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=30s'`,
		`a\' host=/tmp/x dbname=`: `dbname='a\\\' host=/tmp/x dbname=' options='-c client_encoding=UTF8 -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=30s'`,
	} {
		w.calls = nil
		var answer struct{ Create bool }
		if err := w.s.ask(t.Context(), w.s.uid, odooSettings{Socket: "/run/postgresql", Port: 5432}, name, everybodyQuery, &answer); err != nil {
			t.Error(err)
		}
		if len(w.calls) != 1 || !strings.Contains(w.calls[0], " -d "+want+" -c ") {
			t.Errorf("%s: %q", name, w.calls)
		}
	}
	w.calls = nil
	w.mustAllow(argsOf())
	for _, call := range w.calls {
		if strings.HasPrefix(call, "psql ") && !strings.Contains(call, "options='-c client_encoding=UTF8 -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=30s'") {
			t.Errorf("asked without it: %s", call)
		}
	}
}
