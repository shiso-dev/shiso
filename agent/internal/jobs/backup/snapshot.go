package backup

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

// snapshot is an open transaction with an exported snapshot, and what the database says in it.
type snapshot struct {
	session      *copydb.Session
	id           string
	databaseSize int64
	files        map[string]*stored
	problems     []copydb.Problem  // attachments kept anywhere but in the filestore or the database, tables left out
	objects      map[string]object // that pg_dump finds by their names; see objects
	manifest     *copydb.Manifest
}

var series = regexp.MustCompile(`^(?:saas~)?(\d+)\.(\d+)`)

func (j *Job) snapshot(ctx context.Context) (_ *snapshot, err error) {
	s, err := j.DB.Open(ctx, j.bin, snapshotApp)
	if err != nil {
		return nil, err
	}
	defer func() {
		if err != nil {
			s.Close()
			err = queryError(err)
		}
	}()
	if err := s.Exec("SET lock_timeout = " + j.serverLockWait() + "; BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"); err != nil {
		return nil, err
	}
	// now() is the start of the transaction, just before the snapshot: never later than it.
	f, err := s.Row(`SELECT pg_export_snapshot(), to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
 current_setting('server_version_num'), pg_database_size(current_database()), (SELECT left(value, 200) FROM public.ir_config_parameter WHERE key = 'database.uuid'),
 pg_encoding_to_char(encoding), datcollate, datctype,
 (SELECT left(value, 200) FROM public.ir_config_parameter WHERE key = 'database.expiration_date' LIMIT 1),
 (SELECT left(value, 200) FROM public.ir_config_parameter WHERE key = 'database.expiration_reason' LIMIT 1),
 (SELECT left(to_jsonb(c)->>'lastcall', 19) FROM public.ir_cron c JOIN public.ir_model_data d ON d.res_id = c.id
  AND d.model = 'ir.cron' AND d.module = 'mail' AND d.name = 'ir_cron_module_update_notification' LIMIT 1)
 FROM pg_database WHERE datname = current_database()`) // to_jsonb: an Odoo without that column still gets its backup
	if err != nil {
		return nil, err
	}
	m := &copydb.Manifest{Format: 1, Method: "copy", Files: []copydb.File{}, Problems: []copydb.Problem{}, NotChecked: []string{copydb.ExtensionMembers, copydb.ChangedDefinitions}}
	snap := &snapshot{session: s, id: f[0], files: map[string]*stored{}, manifest: m}
	if m.Cutoff, err = time.Parse(time.RFC3339Nano, f[1]); err != nil {
		return nil, err
	}
	version, _ := strconv.Atoi(f[2])
	snap.databaseSize, _ = strconv.ParseInt(f[3], 10, 64)
	m.Database = copydb.Database{Name: j.DB.Name, UUID: f[4], PostgresVersionNum: version, Size: snap.databaseSize,
		Encoding: f[5], Collate: f[6], CType: f[7], Extensions: map[string]string{}}
	if j.bin, err = copydb.ClientDir(j.pgDirs, version/10000); err != nil {
		return nil, err
	}
	ask := exec.CommandContext(ctx, filepath.Join(j.bin, "pg_dump"), "--version")
	ask.Env = j.DB.Env(dumpApp)
	v, err := copydb.Output(ask)
	if err != nil {
		return nil, &copydb.Error{Code: "pg_dump_version_missing", Major: version / 10000, Detail: err.Error()}
	}
	m.PGDumpVersion = strings.TrimSpace(string(v))
	if err := snap.odoo(j.DB.Name); err != nil {
		return nil, err
	}
	_, enterprise := m.Odoo.Modules["web_enterprise"]
	m.Subscription = subscription(enterprise, f[4], f[8], f[9], f[10])
	if err := snap.records(); err != nil {
		return nil, err
	}
	if snap.objects, snap.problems, err = objects(s); err != nil {
		return nil, err
	}
	j.tables = map[string]string{}
	for key, o := range snap.objects {
		if oid, ok := strings.CutPrefix(key, "r"); ok {
			j.tables[oid] = o.name
		}
	}
	return snap, snap.attachments()
}

// subscription keeps of these texts what has the form of Odoo's own.
func subscription(enterprise bool, uuid, until, reason, checked string) *copydb.Subscription {
	s := &copydb.Subscription{Enterprise: &enterprise}
	if uuid != copydb.Null && uuid != "" {
		sum := sha256.Sum256([]byte(uuid))
		s.OdooID = hex.EncodeToString(sum[:])
	}
	if until = until[:min(len(until), len(time.DateOnly))]; isTime(time.DateOnly, until) { // a time may follow
		s.Until = until
	}
	if slices.Contains(copydb.Reasons, reason) {
		s.Reason = reason
	} else if reason != copydb.Null && reason != "" {
		s.Reason = "unknown"
	}
	if checked += "Z"; isTime(utcSecond, checked) { // Odoo writes UTC
		s.CheckedAt = checked
	}
	return s
}

const utcSecond = "2006-01-02T15:04:05Z"

func isTime(layout, text string) bool {
	_, err := time.Parse(layout, text)
	return err == nil && len(text) == len(layout) // Parse also takes fractions of a second
}

// object is a schema, table or sequence. PostgreSQL writes a new version of an object's catalogue rows whenever
// its name, columns or file change, so one that lost its name and got it back is another version too. The
// file is what TRUNCATE, RESTART and many an ALTER TABLE replace.
type object struct{ name, file, version string }

// objects lists everything that pg_dump finds by its name of now, not by its number in the snapshot, but
// PostgreSQL's own (their OIDs are lower). The keys are "r" for a table, "S" for a sequence and "n" for a schema,
// with the OID. The rest needs no look: large objects are read by OID, a snapshot is good in its own database only,
// which nobody can rename while this job is connected, and of an extension the dump has the name and ordinary tables.
//
// pg_dump leaves out the rows of a foreign table without a word, and tables and sequences that belong to an
// extension: CREATE EXTENSION makes those again, without the rows. Only what the extension itself
// registered is dumped, and with a filter only in part. PostGIS's filter is known: it leaves out the
// coordinate systems that PostGIS brings along.
func objects(s *copydb.Session) (all map[string]object, leftOut []copydb.Problem, err error) {
	all = map[string]object{}
	err = s.Rows(`SELECT c.relkind, c.oid, n.nspname || '.' || c.relname, c.relkind = 'f' OR EXISTS (
  SELECT FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid
  WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.refclassid = 'pg_extension'::regclass AND d.deptype = 'e' AND NOT EXISTS (
    SELECT FROM unnest(e.extconfig, e.extcondition) AS own(id, filter)
    WHERE own.id = c.oid AND (own.filter = '' OR e.extname = 'postgis' AND c.relname = 'spatial_ref_sys'))),
  c.relfilenode, hashtextextended(concat_ws(' ', c.xmin, (SELECT string_agg(a.xmin::text, ' ' ORDER BY a.attnum) FROM pg_attribute a WHERE a.attrelid = c.oid)), 0)::text
 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.oid >= 16384 AND c.relkind IN ('r', 'p', 'f', 'S') AND c.relpersistence <> 't'
 UNION ALL SELECT 'n', oid, nspname, false, 0, xmin::text FROM pg_namespace WHERE nspname !~ '^pg_' ORDER BY 3`, func(f []string) error {
		if f[3] == "t" {
			leftOut = append(leftOut, copydb.Problem{Name: f[2], Problem: "left_out", Attachments: []int64{}})
		} else if f[0] != "p" { // it has no rows of its own
			all[f[0]+f[1]] = object{f[2], f[4], f[5]}
		}
		return nil
	})
	return all, leftOut, err
}

// changed is the error table_changed when pg_dump may have read something else than the snapshot has. now is a
// session outside the snapshot. It looks when the dump has locked all tables, which keeps those as they are.
// Schemas are never locked, sequences later or not at all, so it looks at them again when the dump has ended:
// a table that changed or went as soon as it was free does not matter then.
func (s *snapshot) changed(now *copydb.Session, ended <-chan struct{}) error {
	free := map[string]bool{}
	for wait := true; wait; {
		for key := range s.objects {
			if key[0] == 'r' {
				free[key] = true
			}
		}
		// Not in one statement with the objects: those could be from just before the locks. A dump of an earlier
		// attempt, which may not have ended yet, is older than this session.
		err := now.Rows("SELECT l.relation FROM pg_locks l JOIN pg_stat_activity a USING (pid) WHERE l.granted AND "+ownSessions+" AND a.application_name = '"+dumpApp+
			"' AND a.backend_start > (SELECT backend_start FROM pg_stat_activity WHERE pid = pg_backend_pid())",
			func(f []string) error { delete(free, "r"+f[0]); return nil })
		if err != nil {
			return queryError(err)
		}
		if len(free) == 0 {
			break
		}
		select {
		case <-ended:
			wait = false
		case <-time.After(lockPoll):
		}
	}
	if err := s.compare(now, "rSn"); err != nil {
		return err
	}
	<-ended
	return s.compare(now, "Sn")
}

func (s *snapshot) compare(now *copydb.Session, kinds string) error {
	all, _, err := objects(now)
	if err != nil {
		return queryError(err)
	}
	for key, was := range s.objects {
		is := all[key]                                                           // empty when it is gone, which counts too
		restarted := key[0] == 'S' && is.name == was.name && is.file != was.file // a dump has a sequence's value of now anyway
		if is != was && !restarted && strings.Contains(kinds, key[:1]) {
			return &copydb.Error{Code: "table_changed", Detail: was.name}
		}
	}
	return nil
}

func (s *snapshot) odoo(database string) error {
	o := &s.manifest.Odoo
	o.Modules = map[string]string{}
	err := s.session.Rows("SELECT left(name, 200), left(latest_version, 200) FROM public.ir_module_module WHERE state = 'installed'", func(f []string) error {
		o.Modules[f[0]] = f[1]
		return nil
	})
	if err != nil {
		return err
	}
	v := series.FindStringSubmatch(o.Modules["base"])
	if v == nil {
		return &copydb.Error{Code: "not_an_odoo_database", Detail: "no version of the module base"}
	}
	major, _ := strconv.Atoi(v[1])
	minor, _ := strconv.Atoi(v[2])
	num := s.manifest.Database.PostgresVersionNum
	o.MajorVersion, o.Version, o.VersionInfo = v[0], v[0], []int{major, minor}
	o.VersionSource, o.DBName, o.PGVersion = "version of the module base", database, fmt.Sprintf("%d.%d", num/10000, num%10000)
	return nil
}

// records is what a restore test compares with.
func (s *snapshot) records() (err error) {
	m := s.manifest
	err = s.session.Rows("SELECT extname, left(extversion, 200) FROM pg_extension", func(f []string) error {
		m.Database.Extensions[f[0]] = f[1]
		return nil
	})
	if err != nil {
		return err
	}
	m.Records, m.NewestRecord, err = copydb.Records(s.session)
	return err
}

// attachments lists the files the snapshot needs. A name that is not one of Odoo's own, and an
// attachment of another type, is content kept somewhere else: it is listed and never opened. A web
// link is not content.
func (s *snapshot) attachments() error {
	count := &s.manifest.Attachments
	return s.session.Rows("SELECT id, left(type, 200), left(store_fname, 200), file_size, left(checksum, 200), db_datas IS NOT NULL FROM public.ir_attachment", func(f []string) error {
		count.Rows++
		id, _ := strconv.ParseInt(f[0], 10, 64)
		if f[5] == "t" {
			count.InDatabase++
		}
		name := f[2]
		if name == copydb.Null {
			if f[1] == "binary" || f[1] == "url" || f[1] == copydb.Null {
				return nil
			}
			name = f[1]
		}
		if !copydb.StoreName.MatchString(name) {
			s.problems = append(s.problems, copydb.Problem{Name: name, Problem: "unsupported_storage", Attachments: []int64{id}})
			return nil
		}
		count.InFilestore++
		size, _ := strconv.ParseInt(f[3], 10, 64) // NULL: 0
		sha1 := f[4]
		if sha1 == copydb.Null || sha1 == "" { // the name says it too
			sha1 = filepath.Base(name)
		}
		file := s.files[name]
		if file == nil {
			file = &stored{}
			s.files[name] = file
		}
		file.ids, file.size, file.sha1 = append(file.ids, id), append(file.size, size), append(file.sha1, sha1)
		return nil
	})
}
