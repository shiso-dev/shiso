//go:build realpg

package backup

// A dump is the client's own code: loading it must not give that code more than the client has.

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

// asSuperuser makes a function that runs a command on the server when its caller may do that.
func asSuperuser(mark string) string {
	return `CREATE FUNCTION public.f() RETURNS boolean LANGUAGE plpgsql AS $f$ BEGIN
 BEGIN EXECUTE 'COPY (SELECT 1) TO PROGRAM ''echo ran >> ` + mark + `; (setsid sleep 37 >/dev/null 2>&1 &) '''; EXCEPTION WHEN OTHERS THEN NULL; END;
 RETURN true; END $f$;`
}

func TestPGCheckRunsNoCommandOfTheDatabase(t *testing.T) {
	for what, objects := range map[string]string{
		"while it loads":  "CREATE MATERIALIZED VIEW public.mv AS SELECT public.f() AS x;",
		"while it counts": "ALTER TABLE res_company RENAME TO rc; CREATE VIEW public.res_company AS SELECT id, create_date, write_date FROM public.rc WHERE public.f(); INSERT INTO rc DEFAULT VALUES;",
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 3)
			dir := t.TempDir()
			os.Chmod(dir, 0o777)
			mark := filepath.Join(dir, "mark")
			sql(t, w.db, asSuperuser(mark)+objects)
			_, m := w.finished()
			if want := map[bool]int{true: 1}[what == "while it counts"]; m.Records["res_company"] != want {
				t.Errorf("%+v", m.Records)
			}
			if b, err := os.ReadFile(mark); err == nil {
				t.Errorf("a command of the database ran: %q", b)
			}
			if out, _ := exec.Command("sh", "-c", `cat /proc/[0-9]*/cmdline | tr '\0' ' ' | grep -o '[s]leep 37'`).Output(); len(out) > 0 {
				t.Errorf("a process of the database is still there: %s", out)
				exec.Command("sh", "-c", `for p in /proc/[0-9]*; do grep -qz '^37$' $p/cmdline && kill ${p#/proc/}; done`).Run()
			}
		})
	}
}

// Extensions the ordinary role may make itself, and one that only a superuser may.
func TestPGCheckLoadsExtensions(t *testing.T) {
	w := newWorld(t, 3)
	sql(t, w.db, "CREATE EXTENSION pg_trgm; CREATE EXTENSION unaccent; CREATE EXTENSION hstore; COMMENT ON TABLE res_users IS 'Users'")
	asPostgres(t, w.db, "CREATE EXTENSION pg_stat_statements; COMMENT ON SCHEMA public IS 'ours'")
	if _, m := w.finished(); len(m.Database.Extensions) != 5 || !m.Complete {
		t.Errorf("%+v", m.Database.Extensions)
	}
}

// asPostgres runs SQL in a test database as the server's superuser.
func asPostgres(t *testing.T, db, q string) {
	t.Helper()
	bin, sock := pg(t)
	if out, err := exec.Command(filepath.Join(bin, "psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", sock, "-U", "odoo", "-d", db, "-c", q).CombinedOutput(); err != nil {
		t.Fatalf("%s: %v %s", q, err, out)
	}
}

// The counts of the manifest are those of the loaded database.
func TestPGCheckComparesTheCounts(t *testing.T) {
	w := newWorld(t, 3)
	sql(t, w.db, `CREATE TABLE seen (x int); CREATE FUNCTION public.g() RETURNS boolean LANGUAGE sql AS 'SELECT current_database() <> ''restored''';
 ALTER TABLE res_partner RENAME TO rp; CREATE VIEW public.res_partner AS SELECT id, create_date, write_date FROM public.rp WHERE public.g()`)
	if err := w.run(); err != nil {
		t.Fatal(err, w.failure())
	}
	l := w.last()
	_, err := copydb.Check(t.Context(), filepath.Join(w.job.Folder, l.Backup), l.ManifestSHA256, t.TempDir())
	if e, _ := err.(*copydb.Error); e == nil || e.Code != "check_failed" || !strings.Contains(e.Detail, "res_partner") {
		t.Errorf("%+v", err)
	}
}
