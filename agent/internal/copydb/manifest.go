package copydb

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	ManifestFile = "manifest.json"
	DumpFile     = "database.dump"
	FilesDir     = "files"
	// NotCompleteSuffix ends the folder name of a backup that is not complete.
	NotCompleteSuffix = ".not-complete"

	largestManifest = 512 << 20 // some two million files; it is read into memory
)

// Manifest says what a backup holds and how it was made. The release or image that ran is not in it:
// the job cannot see that, SHISO stores it beside the backup.
type Manifest struct {
	Format        int            `json:"format"`
	Complete      bool           `json:"complete"`
	Problems      []Problem      `json:"problems"`    // every missing or damaged file and every table left out; none in a complete backup
	NotChecked    []string       `json:"not_checked"` // what a complete backup may still lack or have wrong without anybody noticing: see ExtensionMembers
	InvocationID  string         `json:"invocation_id"`
	StartedAt     time.Time      `json:"started_at"`
	Cutoff        time.Time      `json:"cutoff"` // everything committed before this moment is in the backup
	FinishedAt    time.Time      `json:"finished_at"`
	Method        string         `json:"method"` // copy
	Attempts      int            `json:"attempts"`
	SetAside      int            `json:"set_aside"` // files Odoo 20's cleanup had renamed to <name>.gc
	Fence         Fence          `json:"fence"`
	Database      Database       `json:"database"`
	Odoo          Odoo           `json:"odoo"`
	Dump          File           `json:"dump"`
	Attachments   Counts         `json:"attachments"`
	Files         []File         `json:"files"`
	PGDumpVersion string         `json:"pg_dump_version"`
	Records       map[string]int `json:"records"`       // rows of a few base tables, in the same snapshot
	NewestRecord  time.Time      `json:"newest_record"` // the newest create or write date among them
	Subscription  *Subscription  `json:"-"`             // for the job's last line only: the dump has it
}

// Subscription is what Odoo itself wrote into the database about its Enterprise subscription, once a week, from
// the answer of its own check. The database is the client's and can hold anything: what has not the form of
// Odoo's own words is left out. The code of the subscription is never read.
type Subscription struct {
	Enterprise *bool  `json:"enterprise"`                  // whether Odoo Enterprise is installed; never nil in a line of the job
	Until      string `json:"enterprise_until,omitempty"`  // the day it ends
	Reason     string `json:"enterprise_reason,omitempty"` // a word of Reasons, or "unknown"
	CheckedAt  string `json:"odoo_checked_at,omitempty"`   // when the scheduled action of that check last ran
	OdooID     string `json:"odoo_id_sha256,omitempty"`    // of database.uuid: good for comparing, and not the ID itself
}

// Reasons are Odoo's words for why the subscription ends.
var Reasons = []string{"trial", "demo", "renewal", "upsell"}

// ExtensionMembers is in the list of what was not checked, always: pg_dump leaves out everything that belongs
// to an extension, because CREATE EXTENSION makes it again. For tables and sequences the backup says so. A
// view, function, type or whole schema that somebody added to an extension by hand (ALTER EXTENSION ... ADD)
// looks in the catalogue like the extension's own, and is missing after a restore.
const ExtensionMembers = "extension_members"

// ChangedDefinitions is in that list too, always. pg_dump locks tables only: a type, function or view that
// somebody changes while the dump is made is in it in its new form, with the values of an enum or a composite
// type, or in one that does not load. The full check, which loads the dump, notices the latter.
const ChangedDefinitions = "changed_definitions"

type Fence struct {
	Kind       string    `json:"kind"`
	CronID     int64     `json:"cron_id"`
	AcquiredAt time.Time `json:"acquired_at"`
}

type Database struct {
	Name               string            `json:"name"`
	UUID               string            `json:"uuid"` // Odoo's database.uuid
	PostgresVersionNum int               `json:"postgres_version_num"`
	Size               int64             `json:"size"` // bytes, loaded
	Encoding           string            `json:"encoding"`
	Collate            string            `json:"collate"`
	CType              string            `json:"ctype"`
	Extensions         map[string]string `json:"extensions"`
}

// Odoo has the fields of the manifest in Odoo's own backups. The exact build is not in the database.
type Odoo struct {
	MajorVersion  string            `json:"major_version"`
	Version       string            `json:"version"`
	VersionInfo   []int             `json:"version_info"`
	VersionSource string            `json:"version_source"`
	PGVersion     string            `json:"pg_version"`
	DBName        string            `json:"db_name"`
	Modules       map[string]string `json:"modules"` // installed modules and their versions
}

type Counts struct {
	Rows        int `json:"rows"`
	InFilestore int `json:"in_filestore"`
	InDatabase  int `json:"in_database"`
}

type File struct {
	Name        string  `json:"name"`
	Size        int64   `json:"size"`
	SHA1        string  `json:"sha1"`
	SHA256      string  `json:"sha256"`
	Attachments []int64 `json:"attachments,omitempty"` // the rows that point at it
}

// Records counts a few tables every Odoo database has, and finds the newest create or write date in them.
func Records(s *Session) (rows map[string]int, newest time.Time, err error) {
	rows = map[string]int{}
	var parts []string
	for _, t := range []string{"res_company", "res_users", "res_partner", "ir_attachment"} {
		parts = append(parts, fmt.Sprintf(`SELECT '%s', count(*), to_char(max(greatest(create_date, write_date)), 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') FROM public.%s`, t, t))
	}
	err = s.Rows(strings.Join(parts, " UNION ALL "), func(f []string) error {
		rows[f[0]], _ = strconv.Atoi(f[1])
		if at, err := time.Parse(time.RFC3339Nano, f[2]); err == nil && at.After(newest) { // NULL in an empty table
			newest = at
		}
		return nil
	})
	return rows, newest, err
}

// WriteJSON writes v as a new file below root and returns its SHA-256.
func WriteJSON(root *os.Root, name string, v any) (sum string, err error) {
	b, err := json.Marshal(v)
	if err != nil {
		return "", err
	}
	if len(b) > largestManifest {
		return "", &Error{Code: "too_many_files"}
	}
	f, err := CreateFile(root, name)
	if err != nil {
		return "", FolderError(err)
	}
	_, err = f.Write(b)
	if err := errors.Join(err, f.Close()); err != nil {
		return "", FolderError(err)
	}
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:]), nil
}

var AttachmentColumns = []string{"id", "store_fname", "file_size", "checksum"}

// CompareRows checks attachment rows, from a dump or a restored database, against the manifest:
// the same rows, each pointing at the same file with the size and SHA-1 that file has. A row may
// differ only where its file is in the list of problems.
func CompareRows(m *Manifest, problems []Problem, rows func(func([]string) error) error) error {
	fail := func(format string, a ...any) error {
		return &Error{Code: "check_failed", Detail: fmt.Sprintf(format, a...)}
	}
	type want struct {
		name      string
		file      *File // nil: listed as a problem
		elsewhere bool  // listed as kept outside the filestore
	}
	wanted := map[int64]want{}
	listed := map[string]bool{}
	for _, p := range problems {
		listed[p.Name] = true
		for _, id := range p.Attachments {
			wanted[id] = want{name: p.Name, elsewhere: p.Problem == "unsupported_storage"}
		}
	}
	for i := range m.Files {
		if f := &m.Files[i]; !listed[f.Name] {
			for _, id := range f.Attachments {
				wanted[id] = want{name: f.Name, file: f}
			}
		}
	}
	n := 0
	err := rows(func(f []string) error {
		n++
		id, name := f[0], f[1]
		key, _ := strconv.ParseInt(id, 10, 64)
		w, ok := wanted[key]
		if name == Null && (!ok || w.elsewhere) {
			delete(wanted, key)
			return nil
		}
		// A name from elsewhere may have been cut, and is then the beginning of the row's.
		if !ok || w.name != name && !(w.elsewhere && strings.HasPrefix(name, w.name)) {
			return fail("attachment %s is not in the manifest with its file", id)
		}
		delete(wanted, key)
		if w.file == nil {
			return nil
		}
		if size, _ := strconv.ParseInt(f[2], 10, 64); size > 0 && size != w.file.Size {
			return fail("attachment %s has another size", id)
		}
		if f[3] != Null && f[3] != "" && f[3] != w.file.SHA1 {
			return fail("attachment %s has another checksum", id)
		}
		return nil
	})
	switch {
	case errors.As(err, new(*Error)):
		return err
	case err != nil:
		return fail("%v", err)
	case len(wanted) > 0:
		return fail("%d attachments of the manifest are not in the database", len(wanted))
	case n != m.Attachments.Rows:
		return fail("%d attachment rows, the manifest has %d", n, m.Attachments.Rows)
	}
	return nil
}

// tableData is the entry of one table's rows in a dump's list of contents: number, 0, the table's OID.
var tableData = regexp.MustCompile(`(?m)^\d+; 0 (\d+) TABLE DATA `)

// CheckDump reads a dump back without a database: its list of contents against the tables (their names
// by OID) that the snapshot has, its attachment rows against the manifest, then the whole file, because
// damage in another table does not show in those rows.
func CheckDump(ctx context.Context, bin string, dump *os.File, m *Manifest, tables map[string]string) error {
	var stderr Tail
	restore := func(args ...string) *exec.Cmd {
		dump.Seek(0, io.SeekStart) // if it fails, pg_restore finds no dump
		cmd := exec.CommandContext(ctx, filepath.Join(bin, "pg_restore"), args...)
		cmd.Env, cmd.Stdin, cmd.Stderr = []string{"LC_ALL=C"}, dump, &stderr
		return cmd
	}
	list, err := Output(restore("--list"))
	if err != nil {
		return &Error{Code: "check_failed", Detail: "the dump is damaged: " + stderr.String()}
	}
	for _, entry := range tableData.FindAllSubmatch(list, -1) {
		delete(tables, string(entry[1]))
	}
	for _, name := range tables {
		return &Error{Code: "check_failed", Detail: "the dump has no data of " + name}
	}
	rows := restore("--data-only", "--schema=public", "--table=ir_attachment", "--file=-")
	out, err := rows.StdoutPipe()
	if err != nil {
		return err
	}
	if err := Start(rows); err != nil {
		return err
	}
	err = CompareRows(m, m.Problems, func(fn func([]string) error) error {
		return DumpRows(bufio.NewReaderSize(out, 1<<16), AttachmentColumns, fn)
	})
	rows.Process.Kill()
	rows.Wait()
	if err != nil {
		return err
	}
	if err := run(restore("--file=/dev/null")); err != nil {
		return &Error{Code: "check_failed", Detail: "the dump is damaged: " + stderr.String()}
	}
	return nil
}
