package copydb

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// Check proves that a finished backup restores: it loads the dump into a private PostgreSQL
// of its own under scratch (one socket, no network, deleted afterwards) and compares every
// attachment row and every file with the manifest. It never uses the server's own PostgreSQL, where
// Odoo would find the copy and run its scheduled actions.
//
// Functions and views in the dump are the client's own code. They run while the dump loads and when a
// view is read, so all of that happens as the loader, never as the superuser.
//
// manifestSHA256 is the one from the job's "done" line, kept outside the folder: whoever can change the
// folder can change the manifest in it. No error means that the backup is exactly what its manifest
// claims; Complete still says whether that is everything.
func Check(ctx context.Context, backup, manifestSHA256, scratch string) (*Manifest, error) {
	parent, err := os.OpenRoot(filepath.Dir(backup))
	if err != nil {
		return nil, FolderError(err)
	}
	defer parent.Close()
	folder, err := OpenFolder(parent, filepath.Base(backup))
	if err != nil {
		return nil, &Error{Code: "check_failed", Detail: "no backup folder: " + err.Error()}
	}
	defer folder.Close()
	m, err := readBackup(folder, filepath.Base(backup), manifestSHA256)
	if err != nil {
		return nil, err
	}
	dump, err := OpenFile(folder, DumpFile) // hashed and loaded from this one opened file
	if err != nil {
		return nil, &Error{Code: "check_failed", Detail: "no dump: " + err.Error(), Files: []Problem{{Name: DumpFile, Problem: "missing"}}}
	}
	defer dump.Close()
	if err := checkFiles(ctx, folder, dump, m); err != nil {
		return nil, err
	}
	bin, err := ClientDir(ClientDirs, m.Database.PostgresVersionNum/10000)
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp(scratch, "restore-")
	if err != nil {
		return nil, FolderError(err)
	}
	defer os.RemoveAll(dir)
	fail := func(what string, err error, out []byte) error {
		return &Error{Code: "restore_failed", Detail: fmt.Sprintf("%s: %v: %s", what, err, out)}
	}
	tool := func(stdin *os.File, name string, args ...string) error {
		var stderr Tail
		cmd := exec.CommandContext(ctx, filepath.Join(bin, name), args...)
		if stdin != nil {
			cmd.Stdin = stdin
		}
		cmd.Env, cmd.Stderr = []string{"LC_ALL=C", "PATH=/usr/bin:/bin"}, &stderr
		if err := run(cmd); err != nil {
			return fail(name, err, stderr.b)
		}
		return nil
	}
	data := filepath.Join(dir, "data")
	if err := tool(nil, "initdb", "-D", data, "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--locale=C", "--no-sync"); err != nil {
		return nil, err
	}
	var log Tail
	server := exec.CommandContext(ctx, filepath.Join(bin, "postgres"), "-D", data, "-k", dir, "-c", "listen_addresses=",
		"-c", "fsync=off", "-c", "jit=off", "-c", "dynamic_shared_memory_type=mmap", "-c", "autovacuum=off")
	server.Env, server.Stderr = []string{"LC_ALL=C", "PATH=/usr/bin:/bin"}, &log
	if err := Start(server); err != nil {
		return nil, fail("postgres", err, nil)
	}
	defer server.Wait()
	defer server.Process.Signal(os.Interrupt) // fast shutdown: it takes its own processes with it

	db := Conn{Host: dir, Port: 5432, Role: "postgres", Name: "postgres"}
	s, err := db.Open(ctx, bin, checkApp)
	for deadline := time.Now().Add(time.Minute); err != nil; s, err = db.Open(ctx, bin, checkApp) {
		if ctx.Err() != nil || time.Now().After(deadline) {
			return nil, fail("postgres", err, log.b)
		}
		time.Sleep(100 * time.Millisecond)
	}
	s.Close()
	if db, err = forLoader(ctx, bin, db, m.Database.Extensions); err != nil {
		return nil, err
	}
	// Without comments: one on an extension that the loader does not own would end the load.
	if _, err := dump.Seek(0, io.SeekStart); err != nil {
		return nil, FolderError(err)
	}
	if err := tool(dump, "pg_restore", "-h", dir, "-U", db.Role, "-d", db.Name, "--no-owner", "--no-acl", "--no-comments", "--exit-on-error"); err != nil {
		return nil, err
	}
	if s, err = db.Open(ctx, bin, checkApp); err != nil {
		return nil, err
	}
	defer s.Close()
	rows, _, err := Records(s)
	if err != nil {
		return nil, fail("count", err, nil)
	}
	for table, n := range m.Records {
		if rows[table] != n {
			return nil, &Error{Code: "check_failed", Detail: fmt.Sprintf("%s has %d rows, the manifest has %d", table, rows[table], n)}
		}
	}
	return m, CompareRows(m, m.Problems, func(fn func([]string) error) error {
		return s.Rows("SELECT id, left(store_fname, 200), file_size, left(checksum, 200) FROM public.ir_attachment", fn)
	})
}

const checkApp = "shiso-restore-check"

// superuserExtensions are made before a dump is loaded, because the loader may not make them. Nothing
// that runs commands, reads files or opens connections may be in this list.
var superuserExtensions = []string{"pg_buffercache", "pg_stat_statements", "postgis", "vector"}

// forLoader makes an empty database for a dump, and the ordinary role that owns it. It returns the only
// way in from then on: the superuser cannot log in any more once the client's code is there.
func forLoader(ctx context.Context, bin string, superuser Conn, extensions map[string]string) (Conn, error) {
	loader := Conn{Host: superuser.Host, Port: superuser.Port, Role: "loader", Name: "restored"}
	inside := "ALTER SCHEMA public OWNER TO loader;\n"
	for _, name := range superuserExtensions {
		if _, ok := extensions[name]; ok {
			inside += "CREATE EXTENSION " + name + " SCHEMA public;\n"
		}
	}
	for _, step := range []struct{ database, sql string }{
		{superuser.Name, "CREATE ROLE loader LOGIN;\nCREATE DATABASE restored OWNER loader TEMPLATE template0;\n"},
		{loader.Name, inside + "ALTER ROLE postgres NOLOGIN;\n"},
	} {
		superuser.Name = step.database
		s, err := superuser.Open(ctx, bin, checkApp)
		if err != nil {
			return Conn{}, err
		}
		err = s.Exec(step.sql)
		s.Close()
		if err != nil {
			return Conn{}, &Error{Code: "restore_failed", Detail: fmt.Sprintf("prepare the database: %v %s", err, s.err.String())}
		}
	}
	return loader, nil
}

func readBackup(folder *os.Root, name, sum string) (m *Manifest, err error) {
	bad := func(detail string) error { return &Error{Code: "check_failed", Detail: detail} }
	f, err := OpenFile(folder, ManifestFile)
	if err != nil {
		return nil, bad("no manifest")
	}
	defer f.Close()
	if info, err := f.Stat(); err != nil || info.Size() > largestManifest {
		return nil, bad("the manifest is too large")
	}
	b, err := io.ReadAll(io.LimitReader(f, largestManifest+1)) // it may be growing
	if err != nil {
		return nil, bad("the manifest is not readable")
	}
	if h := sha256.Sum256(b); hex.EncodeToString(h[:]) != sum {
		return nil, bad("the manifest is not the one this backup finished with")
	}
	if err := json.Unmarshal(b, &m); err != nil || m == nil || m.Format != 1 {
		return nil, bad("the manifest is not readable")
	}
	if named := !strings.HasSuffix(name, NotCompleteSuffix); m.Complete != named || m.Complete != (len(m.Problems) == 0) {
		return nil, bad("the manifest, its list of problems and the folder's name disagree")
	}
	return m, nil
}

// checkFiles compares the folder with the manifest: every file there, whole, and none besides.
func checkFiles(ctx context.Context, folder *os.Root, dump *os.File, m *Manifest) error {
	bad := &Error{Code: "check_failed", Detail: "files differ from the manifest"}
	check := func(opened *os.File, err error, f File) {
		var got Sum
		if err == nil {
			got, err = HashFile(opened)
		}
		switch {
		case err != nil:
			bad.Files = append(bad.Files, Problem{Name: f.Name, Problem: "missing"})
		case got.Size != f.Size:
			bad.Files = append(bad.Files, Problem{Name: f.Name, Problem: "wrong_size"})
		case got.SHA256 != f.SHA256 || got.SHA1 != f.SHA1:
			bad.Files = append(bad.Files, Problem{Name: f.Name, Problem: "wrong_hash"})
		}
	}
	check(dump, nil, m.Dump)
	known := map[string]bool{}
	for _, f := range m.Files {
		if err := ctx.Err(); err != nil {
			return err
		}
		if !StoreName.MatchString(f.Name) {
			bad.Files = append(bad.Files, Problem{Name: f.Name, Problem: "unsupported_storage"})
			continue
		}
		known[f.Name] = true
		opened, err := OpenFile(folder, filepath.Join(FilesDir, f.Name))
		check(opened, err, f)
		opened.Close() // of nil: nothing
	}
	for _, p := range m.Problems { // damaged files are there as they were; missing ones are not
		if known[p.Name] != p.Damaged() {
			bad.Files = append(bad.Files, p)
		}
	}
	err := fs.WalkDir(folder.FS(), FilesDir, func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		if name, _ := filepath.Rel(FilesDir, path); !known[name] {
			bad.Files = append(bad.Files, Problem{Name: name, Problem: "unexpected"})
		}
		return nil
	})
	switch {
	case len(bad.Files) > 0:
		return bad
	case err != nil:
		return FolderError(err)
	}
	return nil
}
