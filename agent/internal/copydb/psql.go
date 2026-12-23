// Package copydb holds what every job that handles a backup shares: how PostgreSQL's programs are
// called, what a backup folder holds, and the check that loads a backup into a private PostgreSQL.
package copydb

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
)

// Conn says which database to use. Host is a socket directory or a host name, as in PGHOST. A
// password, where one is needed, comes from the file PGPASSFILE names and is never seen here.
type Conn struct {
	Host string
	Port int
	Role string
	Name string
}

// Env is everything a PostgreSQL client gets: nothing else of this process's environment.
func (c Conn) Env(app string) []string {
	env := []string{
		"PGHOST=" + c.Host, "PGPORT=" + strconv.Itoa(c.Port), "PGUSER=" + c.Role, "PGDATABASE=" + c.Name,
		"PGAPPNAME=" + app, "PGCLIENTENCODING=UTF8", "PGCONNECT_TIMEOUT=30", "LC_ALL=C", "PATH=/usr/bin:/bin",
	}
	if f := os.Getenv("PGPASSFILE"); f != "" {
		env = append(env, "PGPASSFILE="+f)
	}
	return env
}

// ClientDirs are where Debian, Ubuntu and the PostgreSQL packages for Red Hat put each major version.
var ClientDirs = []string{"/usr/lib/postgresql/*/bin", "/usr/pgsql-*/bin"}

var majorRe = regexp.MustCompile(`(\d+)/bin$`)

// clientDir finds the directory with the client programs of one major version; 0 means the newest
// one, for the first question to a server whose version is not known yet. Never the one in PATH.
func ClientDir(patterns []string, major int) (string, error) {
	best, found := "", 0
	for _, p := range patterns {
		dirs, _ := filepath.Glob(p)
		for _, d := range dirs {
			m := majorRe.FindStringSubmatch(filepath.ToSlash(d))
			if m == nil {
				continue
			}
			if v, _ := strconv.Atoi(m[1]); v > found && (major == 0 || v == major) {
				best, found = d, v
			}
		}
	}
	if best == "" {
		detail := "install the package postgresql-client-" + strconv.Itoa(major)
		if major == 0 {
			detail = "no PostgreSQL client programs on this server"
		}
		return "", &Error{Code: "pg_dump_version_missing", Major: major, Detail: detail}
	}
	return best, nil
}

// starter starts every child from one thread that never ends: the kernel sends Pdeathsig when the
// thread that started the child ends, not the process. A child so dies with this job even when only
// the job itself is killed.
var starter = sync.OnceValue(func() chan func() {
	c := make(chan func())
	go func() {
		runtime.LockOSThread()
		for f := range c {
			f()
		}
	}()
	return c
})

// Start starts a child that dies with this process.
func Start(cmd *exec.Cmd) error {
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGKILL}
	err := make(chan error)
	starter() <- func() { err <- cmd.Start() }
	return <-err
}

func run(cmd *exec.Cmd) error {
	if err := Start(cmd); err != nil {
		return err
	}
	return cmd.Wait()
}

// Output is what a child that dies with this process prints.
func Output(cmd *exec.Cmd) ([]byte, error) {
	var b bytes.Buffer
	cmd.Stdout = &b
	err := run(cmd)
	return b.Bytes(), err
}

// Tail keeps the end of what a program printed on stderr. It goes to the failure file in the backup
// folder, never to the job's output.
type Tail struct{ b []byte }

func (t *Tail) String() string { return string(t.b) }

func (t *Tail) Write(p []byte) (int, error) {
	t.b = append(t.b, p...)
	if n := len(t.b) - 2000; n > 0 {
		t.b = slices.Clone(t.b[n:])
	}
	return len(p), nil
}

// Session is one psql process, held open: its transaction, lock and snapshot live as long as it does.
type Session struct {
	cmd *exec.Cmd
	in  io.WriteCloser
	out *bufio.Reader
	err Tail
	end string // the line that marks the end of an answer
}

// longestRow is the most bytes of one row that a Session reads. A value of the client can be up to 1 GB, so
// every query cuts its texts: left(x, 200), which is longer than anything the job can use.
const longestRow = 1 << 16

// Open connects and turns off every timeout a role or database may have set, by the names this
// server knows (transaction_timeout is new in PostgreSQL 17). From PostgreSQL 14 on, the server also ends a
// query whose client is gone.
func (c Conn) Open(ctx context.Context, bin, app string) (*Session, error) {
	s := &Session{end: "end-" + rand.Text()}
	s.cmd = exec.CommandContext(ctx, filepath.Join(bin, "psql"), "-X", "-w", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=sqlstate")
	s.cmd.Env, s.cmd.Stderr = c.Env(app), &s.err
	in, err := s.cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	out, err := s.cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	s.in, s.out = in, bufio.NewReaderSize(out, longestRow)
	if err := Start(s.cmd); err != nil {
		return nil, err
	}
	err = s.Exec(`SET search_path = pg_catalog;
SELECT set_config(name, '0', false) FROM pg_settings WHERE name IN
  ('statement_timeout', 'lock_timeout', 'idle_in_transaction_session_timeout', 'idle_session_timeout', 'transaction_timeout') \g /dev/null
SELECT set_config(name, '2000', false) FROM pg_settings WHERE name = 'client_connection_check_interval' \g /dev/null
`)
	if err != nil {
		s.Close()
		if ctx.Err() == nil {
			err = &Error{Code: "database_unreachable", Detail: s.err.String()}
		}
		return nil, err
	}
	// The name was never read as connection settings; this is the proof.
	if f, err := s.Row("SELECT current_database()"); err != nil || f[0] != c.Name {
		s.Close()
		return nil, &Error{Code: "wrong_database"}
	}
	return s, nil
}

// SQLError is what psql ended with: the server's SQLSTATE, or "" for a lost connection.
type SQLError struct{ State, Text string }

func (e *SQLError) Error() string { return "sql error " + e.State }

var stateRe = regexp.MustCompile(`(?:ERROR|FATAL):\s+([0-9A-Z]{5})\b`)

// Exec runs statements that answer nothing.
func (s *Session) Exec(sql string) error {
	return s.answer(sql, func([]string) error { return errors.New("unexpected answer") })
}

// Rows runs one SELECT. Fields arrive in COPY's text form: a tab, newline or backslash in a value
// is escaped, so a value cannot pretend to be a row or a field; NULL is the constant Null.
func (s *Session) Rows(query string, fn func(fields []string) error) error {
	return s.answer("COPY ("+query+") TO STDOUT;\n", fn)
}

// Row runs a SELECT that answers exactly one row.
func (s *Session) Row(query string) (fields []string, err error) {
	n := 0
	err = s.Rows(query, func(f []string) error { n++; fields = f; return nil })
	if err == nil && n != 1 {
		err = fmt.Errorf("%d rows, want one", n)
	}
	return fields, err
}

func (s *Session) answer(sql string, fn func([]string) error) error {
	if _, err := io.WriteString(s.in, sql+"COPY (SELECT '"+s.end+"') TO STDOUT;\n"); err != nil {
		return s.ended()
	}
	for {
		row, err := s.out.ReadSlice('\n')
		if err == bufio.ErrBufferFull {
			s.Close()
			return &SQLError{Text: "a row is too long"}
		}
		if err != nil {
			return s.ended()
		}
		line := string(row[:len(row)-1])
		if line == s.end {
			return nil
		}
		if err := fn(strings.Split(line, "\t")); err != nil {
			return err
		}
	}
}

func (s *Session) ended() error {
	s.Close()
	e := &SQLError{Text: s.err.String()}
	if m := stateRe.FindStringSubmatch(e.Text); m != nil {
		e.State = m[1]
	}
	return e
}

// Close ends the session without waiting for its query. The server drops its lock and snapshot.
func (s *Session) Close() {
	s.in.Close()
	s.cmd.Process.Kill()
	s.cmd.Wait()
}

// Null is a NULL in the text form of COPY.
const Null = `\N`

// DumpRows reads the rows of public.ir_attachment out of a data-only dump and passes on the wanted
// columns. Values can be gigabytes (files kept in the database): nothing but the wanted columns is held.
func DumpRows(r *bufio.Reader, want []string, fn func(fields []string) error) error {
	const head = "COPY public.ir_attachment ("
	var line string
	for !strings.HasPrefix(line, head) {
		l, err := r.ReadString('\n')
		if err != nil {
			return errors.New("the dump has no ir_attachment")
		}
		line = l
	}
	names, _, _ := strings.Cut(line[len(head):], ")")
	columns := strings.Split(names, ", ")
	at := make([]int, len(columns)) // column -> position in want, or -1
	found := 0
	for i, c := range columns {
		if at[i] = slices.Index(want, strings.Trim(c, `"`)); at[i] >= 0 {
			found++
		}
	}
	if found != len(want) {
		return errors.New("the dump's ir_attachment lacks a column")
	}
	const longest = 4096 // more than any wanted value; of a longer one the beginning is passed on
	fields := make([][]byte, len(want))
	column, first := 0, true
	for {
		b, err := r.ReadSlice('\n')
		if err != nil && err != bufio.ErrBufferFull {
			return errors.New("the dump ends inside ir_attachment")
		}
		if first && string(b) == "\\.\n" {
			return nil
		}
		first = false
		for len(b) > 0 {
			i := slices.IndexFunc(b, func(c byte) bool { return c == '\t' || c == '\n' })
			value := b
			if i >= 0 {
				value = b[:i]
			}
			if column >= len(at) {
				return errors.New("a row of the dump has too many fields")
			}
			if w := at[column]; w >= 0 {
				fields[w] = append(fields[w], value[:min(len(value), longest-len(fields[w]))]...)
			}
			if i < 0 {
				break
			}
			if b[i] == '\t' {
				column++
			} else {
				if column != len(at)-1 {
					return errors.New("a row of the dump has too few fields")
				}
				row := make([]string, len(want))
				for w := range fields {
					row[w], fields[w] = string(fields[w]), fields[w][:0]
				}
				if err := fn(row); err != nil {
					return err
				}
				column, first = 0, true
			}
			b = b[i+1:]
		}
	}
}
