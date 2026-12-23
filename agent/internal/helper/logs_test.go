package helper

import (
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// realJournalctl refuses what the real program refuses: an option it does not have, and a time
// together with a cursor. The names are the reading options in the help of systemd 252 and 255.
const realJournalctl = `for a in "$@"; do case "${a%%=*}" in
--after-cursor|--all|--boot|--cursor|--grep|--identifier|--lines|--no-full|--no-hostname|--no-pager|--no-tail|--output|--output-fields|--priority|--quiet|--reverse|--since|--system|--unit|--until|--utc) ;;
*) echo "journalctl: unrecognized option '$a'" >&2; exit 1 ;;
esac; done
case "$*" in *--since=*cursor=*|*cursor=*--since=*) echo "Please specify only one of --since=, --cursor=, and --after-cursor=." >&2; exit 1 ;; esac
`

func logCtlFor(t *testing.T, journalBody string, units, containers []string, dockerSock, logDir string) logCtl {
	t.Helper()
	root, _ := filepath.EvalSymlinks(logDir)
	return logCtl{
		allowUnits: units, allowContainers: containers, dockerSock: dockerSock,
		journalctl: fakeSystemctl(t, realJournalctl+journalBody),
		files:      fileReader{patterns: []string{root + "/*.log", root + "/*.key", root + "/privkey*"}},
	}
}

// (e) every malformed field is refused before Docker is asked; containers_test.go has the names.
func TestDockerLogsSendsOneFixedRequest(t *testing.T) {
	f := startEngine(t, map[string]string{"acme-odoo-1": idA}, func(w http.ResponseWriter, r *http.Request) { w.Write([]byte("hello")) })
	c := logCtlFor(t, "exit 0", nil, []string{"acme-odoo-1"}, f.socket, t.TempDir())
	bad := []Request{
		{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: MaxLogLines + 1},        // over 5,000 lines
		{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 0},                      // no limit given
		{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 10, Since: 9, Until: 5}, // until before since
		{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 10, Path: "/x"},         // extra field
		{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 10, Unit: "a.service"},  // extra field
	}
	for _, r := range bad {
		if resp := c.run(context.Background(), r); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", r, resp)
		}
	}
	if len(f.requests()) != 0 {
		t.Fatalf("Docker was asked: %q", f.requests())
	}
	resp := c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 50, Since: 100, Until: 200})
	if !resp.OK || string(resp.Data) != "hello" {
		t.Fatalf("%+v", resp)
	}
	want := "GET /containers/acme-odoo-1/json, GET /containers/" + idA + "/logs?stdout=1&stderr=1&timestamps=1&tail=all&since=100&until=200" // the Engine counts from the end of the log, whatever until is
	if got := strings.Join(f.requests(), ", "); got != want {
		t.Fatalf("Docker saw %q, want %q", got, want)
	}
	c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 50, Since: 100})
	if got := f.requests(); !strings.HasSuffix(got[len(got)-1], "&tail=50&since=100") {
		t.Fatalf("without until the Engine is asked for the newest only: %q", got)
	}
}

func TestDockerLogsAnswersOfTheEngine(t *testing.T) {
	names := map[string]string{"acme-odoo-1": idA}
	f := startEngine(t, names, func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(404) }) // removed between the two requests
	c := logCtlFor(t, "exit 0", nil, []string{"acme-odoo-1"}, f.socket, t.TempDir())
	if resp := c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 5}); resp.Error != CodeNotFound {
		t.Fatalf("%+v", resp)
	}
	big := startEngine(t, names, func(w http.ResponseWriter, r *http.Request) { w.Write([]byte(strings.Repeat("x\n", MaxLogBytes))) })
	c.dockerSock = big.socket
	if resp := c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 5}); resp.OK || resp.Error != CodeTooLarge {
		t.Fatalf("an oversize body is refused, not cut: %+v", resp)
	}
	answer := func(body string) Response { // to a read of a range that has an end
		c.dockerSock = startEngine(t, names, func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, body) }).socket
		return c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: 5, Until: 200})
	}
	if resp := answer("\x01\x00\x00\x00\xff\xff\xff\xff" + "2026"); resp.OK || resp.Error != CodeTooLarge {
		t.Fatalf("an entry over the cap is refused before it is read: %+v", resp)
	}
	if resp := answer(entryFrame("whole\n") + entryFrame("cut\n")[:10]); resp.OK || resp.Error != CodeUnavailable {
		t.Fatalf("an answer that ends inside an entry: %+v", resp)
	}
	// a terminal has no frames, and a line there may never end: it hides nothing that comes after it
	if resp := answer(strings.Repeat("x", MaxLogBytes+1) + "\nafter\n"); !resp.OK || !resp.Truncated || !strings.HasSuffix(string(resp.Data), "\nafter\n") || len(resp.Data) > MaxLogBytes {
		t.Fatalf("a long terminal line: ok=%v truncated=%v, %d bytes", resp.OK, resp.Truncated, len(resp.Data))
	}
}

func entryFrame(s string) string {
	return "\x01\x00\x00\x00" + string(binary.BigEndian.AppendUint32(nil, uint32(len(s)))) + s
}

// The Engine applies tail before until, so what was written later must not hide a past range.
func TestAPastRangeIsReadWhateverCameLater(t *testing.T) {
	early, later := make([]string, 10), make([]string, 20)
	for i := range early {
		early[i] = entryFrame(fmt.Sprintf("early %d\n", i))
	}
	for i := range later {
		later[i] = entryFrame(fmt.Sprintf("later %d\n", i))
	}
	f := startEngine(t, map[string]string{"acme-odoo-1": idA}, func(w http.ResponseWriter, r *http.Request) {
		all := append(append([]string{}, early...), later...)
		from := 0
		if n, err := strconv.Atoi(r.URL.Query().Get("tail")); err == nil {
			from = max(len(all)-n, 0)
		}
		if r.URL.Query().Get("until") != "" {
			all = early
		}
		io.WriteString(w, strings.Join(all[min(from, len(all)):], ""))
	})
	c := logCtlFor(t, "exit 0", nil, []string{"acme-odoo-1"}, f.socket, t.TempDir())
	for limit, cut := range map[int]bool{5: true, 10: false} {
		resp := c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: limit, Until: 200})
		if !resp.OK || resp.Truncated != cut || string(resp.Data) != strings.Join(early[10-limit:], "") {
			t.Errorf("limit %d: %+v %q", limit, resp.Truncated, resp.Data)
		}
	}
}

// (e) a unit not in allow_log_units, a `-` value and a malformed cursor never reach journalctl.
func TestJournalReadOnlyAllowedUnitsAndNoDashValues(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	c := logCtlFor(t, "touch "+marker, []string{"odoo-17.service"}, nil, "", t.TempDir())
	bad := []Request{
		{Type: TypeJournalRead, Unit: "sshd.service", Limit: 10},
		{Type: TypeJournalRead, Unit: "odoo-17.service@x", Limit: 10},
		{Type: TypeJournalRead, Unit: "-odoo-17.service", Limit: 10},
		{Type: TypeJournalRead, Unit: "--unit=odoo-17.service", Limit: 10},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 10, Cursor: "-x"},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 10, Cursor: "a b"},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 10, Cursor: "s=1;" + strings.Repeat("a", 600)},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 0},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: MaxLogLines + 1},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 10, Since: -1},
		{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 10, Path: "/x"},
	}
	for _, r := range bad {
		if resp := c.run(context.Background(), r); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", r, resp)
		}
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("journalctl ran for a refused request")
	}
}

func TestJournalReadRunsOneFixedArgv(t *testing.T) {
	out := filepath.Join(t.TempDir(), "argv")
	c := logCtlFor(t, `printf '%s\n' "$@" > `+out+`; echo '{"MESSAGE":"a"}'`, []string{"odoo-17.service"}, nil, "", t.TempDir())
	resp := c.run(context.Background(), Request{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 20, Since: 100, Until: 200, Cursor: "s=abc;i=1"})
	if !resp.OK || !strings.Contains(string(resp.Data), `"MESSAGE"`) {
		t.Fatalf("%+v", resp)
	}
	b, _ := os.ReadFile(out)
	want := "--no-pager\n--all\n--output=json\n--output-fields=MESSAGE,PRIORITY,_LINE_BREAK,_STREAM_ID,_SYSTEMD_UNIT,_SYSTEMD_INVOCATION_ID,_TRANSPORT\n--utc\n--unit=odoo-17.service\n--until=@200\n--after-cursor=s=abc;i=1\n" // journalctl refuses --since with a cursor
	if string(b) != want {
		t.Fatalf("argv:\n%s\nwant:\n%s", b, want)
	}
	resp = c.run(context.Background(), Request{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 20})
	b, _ = os.ReadFile(out)
	if !resp.OK || !strings.HasSuffix(string(b), "--unit=odoo-17.service\n--reverse\n--lines=20\n") {
		t.Fatalf("without a cursor the newest lines are asked for: %s", b)
	}
}

func TestJournalReadCutsAtTheCapAndSaysSo(t *testing.T) {
	c := logCtlFor(t, `yes '{"MESSAGE":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}' | head -c 6000000`, []string{"odoo-17.service"}, nil, "", t.TempDir())
	resp := c.run(context.Background(), Request{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: 20, Cursor: "s=1"})
	if !resp.OK || !resp.Truncated || len(resp.Data) > MaxLogBytes || len(resp.Data) == 0 || resp.Data[len(resp.Data)-1] != '\n' {
		t.Fatalf("ok=%v truncated=%v len=%d", resp.OK, resp.Truncated, len(resp.Data))
	}
}

// Over the cap the oldest entries go, never the newest: what somebody writes to a log must not hide
// what happens after it.
func TestTheNewestLinesSurviveTheCap(t *testing.T) {
	line := strings.Repeat("x", 1000)
	stored := make([]string, MaxLogLines)
	for i := range stored {
		stored[i] = fmt.Sprintf(`{"MESSAGE":"%d %s"}`, i, line) + "\n"
	}
	stored[MaxLogLines-1] = `{"MESSAGE":"the newest"}` + "\n"
	check := func(name string, resp Response) {
		t.Helper()
		data := string(resp.Data)
		first, _, _ := strings.Cut(data, "\n")
		if !resp.OK || !resp.Truncated || len(data) > MaxLogBytes || len(data) < MaxLogBytes/4 || !strings.HasSuffix(data, stored[MaxLogLines-2]+stored[MaxLogLines-1]) || !strings.HasSuffix(first, `x"}`) {
			t.Errorf("%s: ok=%v error=%s truncated=%v, %d bytes, ends in %.60q", name, resp.OK, resp.Error, resp.Truncated, len(data), data[max(len(data)-60, 0):])
		}
	}
	f := startEngine(t, map[string]string{"acme-odoo-1": idA}, func(w http.ResponseWriter, r *http.Request) {
		n, _ := strconv.Atoi(r.URL.Query().Get("tail"))
		io.WriteString(w, strings.Join(stored[len(stored)-n:], ""))
	})
	dir := t.TempDir()
	oldest := filepath.Join(dir, "journal")
	os.WriteFile(oldest, []byte(strings.Join(stored, "")), 0o600)
	c := logCtlFor(t, `case "$*" in *--reverse*) tac `+oldest+`;; *) cat `+oldest+`;; esac`, []string{"odoo-17.service"}, []string{"acme-odoo-1"}, f.socket, dir)
	check("container", c.run(context.Background(), Request{Type: TypeDockerLogs, Container: "acme-odoo-1", Limit: MaxLogLines}))
	check("journal", c.run(context.Background(), Request{Type: TypeJournalRead, Unit: "odoo-17.service", Limit: MaxLogLines}))
}

// (e) file.tail: only the log patterns, never a key or credential file, whatever the pattern says.
func TestFileTailRefusals(t *testing.T) {
	dir := t.TempDir()
	root, _ := filepath.EvalSymlinks(dir)
	for name, body := range map[string]string{"pg.log": "line1\nline2\n", "x.key": "k", "privkey.pem": "k", "other.txt": "o", "id_rsa.log": "k", "credentials.log": "c", ".env.log": "e"} {
		os.WriteFile(filepath.Join(dir, name), []byte(body), 0o644)
	}
	os.Symlink(filepath.Join(dir, "x.key"), filepath.Join(dir, "innocent.log"))
	c := logCtlFor(t, "exit 0", nil, nil, "", dir)
	for _, name := range []string{"x.key", "privkey.pem", "other.txt", "id_rsa.log", "credentials.log", ".env.log", "innocent.log"} {
		if resp := c.run(context.Background(), Request{Type: TypeFileTail, Path: root + "/" + name, Offset: 0, Limit: 100}); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%s: %+v", name, resp)
		}
	}
	for _, p := range []string{"/etc/passwd", root + "/../etc/passwd", "relative.log", root + "/pg.log/"} {
		if resp := c.run(context.Background(), Request{Type: TypeFileTail, Path: p, Limit: 100}); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%s: %+v", p, resp)
		}
	}
	if resp := c.run(context.Background(), Request{Type: TypeFileTail, Path: root + "/pg.log", Limit: MaxLogBytes + 1}); resp.OK || resp.Error != CodeRefused {
		t.Errorf("over the cap: %+v", resp)
	}
}

func TestFileTailOffsetsSizeAndGeneration(t *testing.T) {
	dir := t.TempDir()
	root, _ := filepath.EvalSymlinks(dir)
	path := root + "/pg.log"
	os.WriteFile(path, []byte("line1\nline2\nline3\n"), 0o644)
	c := logCtlFor(t, "exit 0", nil, nil, "", dir)
	a := c.run(context.Background(), Request{Type: TypeFileTail, Path: path, Offset: 6, Limit: 100})
	if !a.OK || string(a.Data) != "line2\nline3\n" || a.Size != 18 || a.Start != 6 || a.Generation == "" {
		t.Fatalf("%+v", a)
	}
	end := c.run(context.Background(), Request{Type: TypeFileTail, Path: path, Offset: -1, Limit: 8})
	if !end.OK || string(end.Data) != "e2\nline3\n"[1:] || end.Start != 10 {
		t.Fatalf("from the end: %+v %q", end, end.Data)
	}
	past := c.run(context.Background(), Request{Type: TypeFileTail, Path: path, Offset: 99, Limit: 100})
	if !past.OK || len(past.Data) != 0 || past.Size != 18 {
		t.Fatalf("an offset past the end is an empty read that says the size: %+v", past)
	}
	os.Remove(path) // rotation: a new file at the same path
	os.WriteFile(path, []byte("new\n"), 0o644)
	b := c.run(context.Background(), Request{Type: TypeFileTail, Path: path, Offset: 0, Limit: 100})
	if !b.OK || b.Generation == a.Generation && b.Size == a.Size {
		t.Fatalf("the generation must tell a new file: %q vs %q", a.Generation, b.Generation)
	}
}

func TestLogConfigKeys(t *testing.T) {
	c, err := ParseConfig("allow_log_units = [\"odoo-17.service\", \"shiso-agent.service\"]\nallow_log_paths = [\"/var/log/x/*.log\"]\n")
	if err != nil || len(c.AllowLogUnits) != 2 || len(c.AllowLogPaths) != 1 {
		t.Fatalf("%+v %v", c, err)
	}
	d, _ := ParseConfig("")
	if len(d.AllowLogUnits) != 0 || len(d.AllowLogPaths) == 0 {
		t.Fatalf("the unit list is empty by default and the log patterns are not: %+v", d)
	}
	for _, p := range []string{"/var/log/postgresql/*.log", "/var/log/nginx/*.log", "/var/log/caddy/*.log", "/var/log/traefik/*.log"} {
		found := false
		for _, have := range d.AllowLogPaths {
			found = found || have == p
		}
		if !found {
			t.Errorf("default log patterns miss %s", p)
		}
	}
	for _, bad := range []string{"allow_log_units = [\"-x.service\"]", "allow_log_units = [\"a@b.service\"]", "allow_log_paths = [\"../x\"]"} {
		if _, err := ParseConfig(bad); err == nil {
			t.Errorf("%q should not parse", bad)
		}
	}
}

func TestTheThreeLogRequestsAreDispatched(t *testing.T) {
	s := NewServer(Config{AllowLogPaths: []string{"/nonexistent/*.log"}}, "t", 1, nil)
	for _, typ := range []string{TypeDockerLogs, TypeJournalRead, TypeFileTail} {
		if resp := s.dispatch(context.Background(), Request{Type: typ}); resp.Error != CodeRefused || resp.Message == "unknown request type" {
			t.Errorf("%s: %+v", typ, resp)
		}
	}
}
