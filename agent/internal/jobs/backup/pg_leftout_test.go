//go:build realpg

package backup

// Tables that pg_dump leaves out without a word.

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

func TestPGTablesLeftOutOfTheDump(t *testing.T) {
	const table = "CREATE TABLE sale_order AS SELECT g AS id FROM generate_series(1, 100) g; CREATE EXTENSION hstore; "
	for what, c := range map[string]struct {
		sql  string
		want []string
	}{
		"tables of an extension":    {table + "ALTER EXTENSION hstore ADD TABLE sale_order; ALTER EXTENSION hstore ADD TABLE res_partner", []string{"public.res_partner", "public.sale_order"}},
		"a table of another schema": {table + "CREATE SCHEMA client; ALTER TABLE sale_order SET SCHEMA client; ALTER EXTENSION hstore ADD TABLE client.sale_order", []string{"client.sale_order"}},
		"a partitioned table":       {table + "CREATE TABLE p (x int) PARTITION BY LIST (x); CREATE TABLE p1 PARTITION OF p DEFAULT; INSERT INTO p VALUES (1); ALTER EXTENSION hstore ADD TABLE p1", []string{"public.p1"}},
		"a sequence":                {table + "CREATE SEQUENCE ir_sequence_012; ALTER EXTENSION hstore ADD SEQUENCE ir_sequence_012", []string{"public.ir_sequence_012"}},
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 3)
			sql(t, w.db, c.sql)
			err := w.run()
			l := w.last()
			if code(err) != "not_complete" || l.Event != "not_complete" || l.LeftOut != len(c.want) || l.Missing+l.Damaged != 0 {
				t.Fatalf("%v %+v", err, l)
			}
			b, _ := os.ReadFile(filepath.Join(w.job.Folder, l.Backup, copydb.ManifestFile))
			var m copydb.Manifest
			if err := json.Unmarshal(b, &m); err != nil {
				t.Fatal(err)
			}
			var got []string
			for _, p := range m.Problems {
				if p.Problem != "left_out" {
					t.Errorf("%+v", p)
				}
				got = append(got, p.Name)
			}
			if strings.Join(got, " ") != strings.Join(c.want, " ") || m.Complete {
				t.Errorf("named %v, want %v", got, c.want)
			}
		})
	}
}

// A table on another server is not in the dump either.
func TestPGForeignTable(t *testing.T) {
	w := newWorld(t, 3)
	asPostgres(t, w.db, "CREATE FOREIGN DATA WRAPPER w; CREATE SERVER s FOREIGN DATA WRAPPER w; CREATE FOREIGN TABLE elsewhere (id int) SERVER s; ALTER FOREIGN TABLE elsewhere OWNER TO "+owner+"; ALTER SERVER s OWNER TO "+owner)
	if err := w.run(); code(err) != "not_complete" || w.last().LeftOut != 1 {
		t.Errorf("%v %+v %s", err, w.last(), w.failure())
	}
}

// What must not be reported: ordinary extensions, empty tables, tables without columns, unlogged and
// partitioned ones, other schemas, and a schema of the job's own name.
func TestPGNothingLeftOut(t *testing.T) {
	w := newWorld(t, 3)
	sql(t, w.db, `CREATE EXTENSION hstore; CREATE EXTENSION pg_trgm; CREATE EXTENSION unaccent; CREATE TABLE nothing (); CREATE UNLOGGED TABLE quick (x int); INSERT INTO quick VALUES (1);
 CREATE TABLE p (x int) PARTITION BY LIST (x); CREATE TABLE p1 PARTITION OF p DEFAULT; INSERT INTO p VALUES (1); CREATE SCHEMA client; CREATE TABLE client."a b
c" (x int); CREATE MATERIALIZED VIEW mv AS SELECT 1 AS x; CREATE SEQUENCE own`)
	w.finished()
}

// A table whose rows an extension registered for dumping is in the dump, unless a filter keeps only some.
func TestPGRegisteredTablesOfAnExtension(t *testing.T) {
	for filter, want := range map[string]string{"": "", "WHERE x > 1": "not_complete"} {
		w := newWorld(t, 1)
		sql(t, w.db, "CREATE EXTENSION hstore; CREATE TABLE own (x int); INSERT INTO own VALUES (1), (2); ALTER EXTENSION hstore ADD TABLE own")
		asPostgres(t, w.db, "UPDATE pg_extension SET extconfig = ARRAY['own'::regclass::oid], extcondition = ARRAY['"+filter+"'] WHERE extname = 'hstore'")
		if err := w.run(); code(err) != want {
			t.Errorf("filter %q: %v %s", filter, err, w.failure())
		}
	}
}

// Whatever pg_dump may leave out for a reason nobody thought of.
func TestPGTableWithoutRowsInTheDump(t *testing.T) {
	w := newWorld(t, 1)
	w.at("dumped", 0, func() { w.job.tables["99"] = "public.other" })
	w.failed("check_failed")
	if !strings.Contains(w.failure(), "public.other") {
		t.Errorf("the table is not named: %s", w.failure())
	}
}
