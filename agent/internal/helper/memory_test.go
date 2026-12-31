package helper

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const (
	backupJob = "shiso-job-backup-acme.service"
	deployJob = "shiso-job-deploy-acme.service"
)

// lines is a log that the server's goroutines write and the test reads.
type lines struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (l *lines) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.Write(p)
}

// has waits a moment: the server logs a request after its answer went out.
func (l *lines) has(n int, text string) bool {
	for range 200 {
		l.mu.Lock()
		found := strings.Count(l.buf.String(), text)
		l.mu.Unlock()
		if found >= n {
			return true
		}
		time.Sleep(5 * time.Millisecond)
	}
	return false
}

// memoryHelper is a helper at a real socket. shown is what systemd says about every unit, %s its
// name; the file has the arguments of each systemctl that was to change something.
func memoryHelper(t *testing.T, shown string, allow ...string) (socket string, changed func() string, log *lines) {
	t.Helper()
	calls := filepath.Join(t.TempDir(), "calls")
	sc := fakeSystemctl(t, `if [ "$3" = show ]; then for a in "$@"; do u=$a; done; printf '`+shown+`' "$u" "$u"; exit 0; fi
echo "$*" >>`+calls)
	log = &lines{}
	socket, _ = serve(t, newTree(t), agentUID, func(s *Server) {
		s.Log = slog.New(slog.NewTextHandler(log, nil))
		s.service = serviceCtl{allowUnits: allow, systemctl: sc}
	})
	return socket, func() string { b, _ := os.ReadFile(calls); return string(b) }, log
}

const idle = `Id=%s\nNames=%s\nLoadState=loaded\nActiveState=inactive\n`

// The agent's own user asks, past the agent: a server can be taken over, and the helper is root.
func TestJobMemoryRefusesEveryOtherUnitNumberAndField(t *testing.T) {
	allow := []string{backupJob, deployJob, "odoo.service", "shiso-copy-12.service", "shiso-jobs.slice", "shiso-job-backup.service",
		"shiso-job-Backup-x.service", "shiso-job-backup-X.service", "shiso-job-restore-acme.service", "sshd.service"}
	sock, changed, log := memoryHelper(t, idle, allow...)
	ask := func(unit, limit, more string) string {
		u, _ := json.Marshal(unit)
		return `{"type":"job.memory","unit":` + string(u) + `,"limit":` + limit + more + `}`
	}
	var asked []string
	for _, unit := range append(allow[1:], "", "shiso-job-backup-other.service", "shiso-job-backup-acme", "-"+backupJob, backupJob+" ", backupJob+"\n",
		"shiso-job-backup-*.service", "shiso-job-backup-a%i.service", "../"+backupJob, "system.slice", "-.slice") {
		asked = append(asked, ask(unit, "1024", ""))
	}
	for _, limit := range []string{"0", "1", "255", "-1", "-1024", "null", `"1024"`, `"50%"`, `"infinity"`, "infinity", "1024.5", "1e3", "true", "[1024]", "99999999999999999999"} {
		asked = append(asked, ask(backupJob, limit, ""))
	}
	for _, more := range []string{`"path":"/x"`, `"method":"POST"`, `"container":"acme"`, `"properties":["MemoryMax"]`, `"since":1`, `"until":1`,
		`"cursor":"c"`, `"offset":1`, `"property":"CPUQuota"`, `"memory_max":"infinity"`} {
		asked = append(asked, ask(backupJob, "1024", ","+more))
	}
	asked = append(asked, `{"type":"job.memory","unit":"`+backupJob+`"}`, `{"type":"job.memory","limit":1024}`, `{"type":"job.memory"}`)
	for _, req := range asked {
		if resp := raw(t, sock, []byte(req)); resp.OK || resp.Error != CodeRefused && resp.Error != CodeBadRequest || resp.Message == UnknownType {
			t.Errorf("%s: %+v", req, resp)
		}
	}
	if got := changed(); got != "" {
		t.Fatalf("something was changed on the server:\n%s", got)
	}
	if !log.has(len(asked), "level=") {
		t.Errorf("not every refusal is in the log:\n%s", log.buf.String())
	}
}

// What systemd says about the unit counts, not only its name.
func TestJobMemoryLooksAtTheUnitThatSystemdMeans(t *testing.T) {
	for name, shown := range map[string]string{
		"it runs":           `Id=%s\nNames=%s\nLoadState=loaded\nActiveState=active\n`,
		"it starts":         `Id=%s\nNames=%s\nLoadState=loaded\nActiveState=activating\n`,
		"it stops":          `Id=%s\nNames=%s\nLoadState=loaded\nActiveState=deactivating\n`,
		"there is none":     `Id=%s\nNames=%s\nLoadState=not-found\nActiveState=inactive\n`,
		"another unit":      `Id=` + deployJob + `\nNames=%s\nLoadState=loaded\nActiveState=inactive\n`,
		"also a deploy job": `Id=%s\nNames=%s ` + deployJob + `\nLoadState=loaded\nActiveState=inactive\n`,
		"no answer":         ``,
	} {
		sock, changed, log := memoryHelper(t, shown, backupJob)
		resp := raw(t, sock, []byte(`{"type":"job.memory","unit":"`+backupJob+`","limit":1024}`))
		if resp.OK || resp.Error != CodeRefused || resp.Message == UnknownType || changed() != "" || !log.has(1, "outcome=refused") {
			t.Errorf("%s: %+v, changed %q", name, resp, changed())
		}
	}
}

// 256 MB is the least; more than the unit has today is cut to that, and the answer says both.
func TestJobMemorySetsTheSmallerOfValueAndLimit(t *testing.T) {
	for unit, most := range map[string]int{backupJob: 2048, "shiso-job-transfer-acme.service": 2048, "shiso-job-restoretest-acme.service": 1024} {
		for _, asked := range []int{256, 1024, 2048, 2049, 1_000_000} {
			want := min(asked, most)
			sock, changed, _ := memoryHelper(t, idle, unit)
			set, limit, err := Client{Socket: sock}.JobMemory(context.Background(), unit, asked)
			if err != nil || set != want || limit != most {
				t.Errorf("%s %d: set %d of %d, %v", unit, asked, set, limit, err)
			}
			if got := changed(); got != fmt.Sprintf("--no-pager --no-ask-password --runtime set-property -- %s MemoryMax=%dM\n", unit, want) {
				t.Errorf("%s %d: %q", unit, asked, got)
			}
		}
	}
	if sock, changed, _ := memoryHelper(t, strings.Replace(idle, "inactive", "failed", 1), backupJob); true { // the last run failed
		if _, _, err := (Client{Socket: sock}).JobMemory(context.Background(), backupJob, 1024); err != nil || changed() == "" {
			t.Errorf("%v", err)
		}
	}
}

// The limits are those in the units that `job allow` makes: a request may lower one and never raise it.
func TestJobMemoryLimitsAreThoseOfTheUnits(t *testing.T) {
	for kind, unit := range map[string]string{"backup": "unit.go", "restoretest": "restoretest.go"} {
		b, err := os.ReadFile(filepath.Join("..", "jobs", unit))
		if line := fmt.Sprintf("\nMemoryMax=%dG\n", unitMemoryMB[kind]/1024); err != nil || strings.Count(string(b), "\nMemoryMax=") != 1 || !strings.Contains(string(b), line) {
			t.Errorf("%s has another limit than %q, %v", unit, line, err)
		}
	}
}

// Nothing else that the helper is asked changes the memory of a unit, and a failure says no text of systemd's.
func TestJobMemoryThatSystemdRefusesIsAFailure(t *testing.T) {
	sock, _ := serve(t, newTree(t), agentUID, func(s *Server) {
		s.service = serviceCtl{allowUnits: []string{backupJob}, systemctl: fakeSystemctl(t,
			`if [ "$3" = show ]; then printf '`+idle+`' "$6" "$6"; exit 0; fi; echo secret >&2; exit 1`)}
	})
	var he *Error
	if _, _, err := (Client{Socket: sock}).JobMemory(context.Background(), backupJob, 1024); !errors.As(err, &he) || he.Code != CodeUnavailable || strings.Contains(he.Message, "secret") {
		t.Errorf("%v", err)
	}
}
