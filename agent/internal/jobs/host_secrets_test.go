//go:build realhost

package jobs_test

// Secrets for a job, on a real server: SHISO (a stand-in) to the agent, in its own unit and with its
// journal, to a job in a unit with the sandbox of the backup job. The job is a test program: it says the
// SHA-256 of what it got. The value is made up in each run, and no unit, file or command line has it.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/journal"
	"github.com/shiso-dev/shiso/agent/internal/taskrun"
)

const (
	secretsUnit = "shiso-job-test-secrets.service"
	secretsJob  = "/etc/systemd/system/" + secretsUnit
	secretsPath = "/var/lib/shiso-jobs/shiso-job-test-secrets/" + secrets.Name
	agentState  = "/var/lib/shiso-agent"
	testAgent   = "00000000-0000-4000-8000-00000000000a"
	testMachine = "0123456789abcdef0123456789abcdef"
)

func sum(s string) string {
	h := sha256.Sum256([]byte(s))
	return hex.EncodeToString(h[:])
}

// secretsEnd is this program as one of the two ends, each in its unit.
func secretsEnd(end string) {
	if end == "job" {
		values, err := secrets.Take("/run/shiso-job/request", "shiso-agent", "password")
		if err != nil {
			fmt.Println("refused:", err)
			return
		}
		fmt.Println("got", sum(values["password"]))
		time.Sleep(4 * time.Second) // the search looks at the running job too
		return
	}
	task, delay := os.Getenv("SECRETS_TASK"), 2*time.Second
	_, key, _ := ed25519.GenerateKey(nil)
	c := client.New(client.Options{BaseURL: os.Getenv("SECRETS_URL"), AgentID: testAgent, Key: key, MachineID: testMachine, Protocol: client.Range{Min: 1, Max: 1}})
	j, err := journal.Open(agentState + "/journal.db")
	if err != nil {
		panic(err)
	}
	locks, err := taskrun.NewLocks(agentState + "/locks")
	if err != nil {
		panic(err)
	}
	args := map[string]any{}
	hash, _ := canonicaljson.ArgsSHA256(args)
	start := taskrun.Type{Name: "test.start", Version: 1, Mutation: true, Timeout: 80 * time.Second,
		ValidateArgs: func(map[string]any) error { return nil },
		Run: func(ctx context.Context, rc taskrun.RunContext) (map[string]any, error) {
			values, err := rc.Secrets(ctx)
			if err != nil {
				return nil, err
			}
			runsAs, err := helper.Client{}.SystemdShow(ctx, secretsUnit, "User")
			if err != nil {
				return nil, err
			}
			err = secrets.Give(ctx, jobs.RequestFolder(secretsUnit), strings.TrimPrefix(strings.TrimSpace(runsAs), "User="), values, func(ctx context.Context) error {
				time.Sleep(delay) // time for somebody else to come first, or for the agent to die
				return helper.Client{}.ServiceAction(ctx, "start", secretsUnit)
			})
			return map[string]any{"result": "started"}, err
		}}
	engine := taskrun.NewEngine(taskrun.Config{AgentID: testAgent, EnrolledMachineID: testMachine, StateDir: agentState, ProtocolMin: 1, ProtocolMax: 1,
		MachineID: func() (string, error) { return testMachine, nil }, Journal: j, Locks: locks,
		Types: map[string]taskrun.Type{"test.start": start}, Secrets: c.JobSecrets})
	now := time.Now().UTC()
	envelope, err := canonicaljson.Marshal(map[string]any{
		"task_id": task, "agent_id": testAgent, "protocol": int64(1), "type": "test.start", "type_version": int64(1),
		"operation_id": testAgent, "step_id": "start", "args": args, "args_sha256": hash, "resource": "host:1",
		"fencing_generation": int64(1), "authority_ref": "approval:1",
		"issued_at": now.Format("2006-01-02T15:04:05Z"), "expires_at": now.Add(time.Hour).Format("2006-01-02T15:04:05Z"),
	})
	if err != nil {
		panic(err)
	}
	if err := engine.Handle(context.Background(), envelope); err != nil {
		panic(err)
	}
	engine.Wait(90 * time.Second)
	entry, err := j.Get(task)
	if err != nil {
		panic(err)
	}
	fmt.Printf("%s %s\n", entry.Latest().State, entry.Latest().Output)
}

// unitForSecrets is the backup job's unit as it is shipped, with the lines for a database left out.
func unitForSecrets(t *testing.T, user string) string {
	t.Helper()
	source, err := os.ReadFile("/root/unit.go")
	if err != nil {
		t.Fatal(err)
	}
	_, text, ok1 := strings.Cut(string(source), "[Unit]\n")
	text, _, ok2 := strings.Cut(text, "`))")
	if !ok1 || !ok2 {
		t.Fatal("unit.go has no template")
	}
	text = strings.ReplaceAll(text, "{{.Request}}", filepath.Dir(secretsPath))
	text = strings.ReplaceAll(text, " -{{.U.Conf}}", "")
	text = regexp.MustCompile(`(?m)^.*\{\{.*\n`).ReplaceAllString(text, "")
	text = "[Unit]\nDescription=secrets test\n" + strings.Replace(text, "[Service]\n",
		"[Service]\nUser="+user+"\nEnvironment=SECRETS_END=job\nExecStart=/usr/local/bin/host.test\n", 1)
	for _, must := range []string{"PrivateNetwork=yes", "BindReadOnlyPaths=" + filepath.Dir(secretsPath) + ":", "ProtectSystem=strict", "RestrictAddressFamilies=AF_UNIX"} {
		if !strings.Contains(text, must) {
			t.Fatalf("the sandbox has no %s:\n%s", must, text)
		}
	}
	return text
}

func setUpSecrets(t *testing.T) {
	t.Helper()
	before, err := os.ReadFile(conf)
	if err != nil {
		t.Fatal(err)
	}
	after, err := helper.EditUnits(string(before), secretsUnit, true)
	if err != nil {
		t.Fatal(err)
	}
	dropIn := "/run/systemd/system/shiso-agent.service.d"
	t.Cleanup(func() {
		sh(t, "systemctl stop shiso-agent "+secretsUnit) // a start of a job that runs would change nothing
		os.WriteFile(conf, before, 0o644)
		os.Remove(secretsJob)
		os.RemoveAll(dropIn)
		os.RemoveAll("/var/lib/shiso-jobs")
		try("bash", "-c", "rm -rf "+agentState+"/*; systemctl daemon-reload; systemctl reset-failed; systemctl restart shiso-agent-helper")
	})
	os.WriteFile(conf, []byte(after), 0o644)
	os.WriteFile(secretsJob, []byte(unitForSecrets(t, "odoo")), 0o644)
	sh(t, "install -d -m 0755 /var/lib/shiso-jobs && install -d -m 0750 -o shiso-agent -g odoo "+filepath.Dir(secretsPath))
	os.MkdirAll(dropIn, 0o755)
	sh(t, "systemctl daemon-reload; systemctl restart shiso-agent-helper; sleep 1; systemctl is-active shiso-agent-helper")
}

// startAgent starts one task of the agent in its own unit and does not wait for it.
func startAgent(t *testing.T, url, task string) {
	t.Helper()
	os.Remove("/run/task.out")
	os.WriteFile("/run/systemd/system/shiso-agent.service.d/test.conf", []byte("[Unit]\nStartLimitIntervalSec=0\n[Service]\nType=oneshot\nRestart=no\nReadWritePaths=-/var/lib/shiso-jobs\nExecStart=\nExecStart=/usr/local/bin/host.test\n"+
		"Environment=SECRETS_END=agent\nEnvironment=SECRETS_URL="+url+"\nEnvironment=SECRETS_TASK="+task+"\nStandardOutput=truncate:/run/task.out\n"), 0o644)
	sh(t, "systemctl daemon-reload; systemctl start --no-block shiso-agent.service")
}

func waitFor(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for range 300 {
		if ok() {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	out, _ := try("bash", "-c", "journalctl -n 40 -u shiso-agent -u "+secretsUnit+"; cat /run/task.out")
	t.Fatalf("%s does not come\n%s", what, out)
}

func jobSaid(text string) bool {
	out, _ := try("journalctl", "-o", "cat", "-u", secretsUnit)
	return strings.Contains(out, text)
}

// places where text can be read on this server, outside the memory of a process.
func places(t *testing.T, text string) (found []string) {
	t.Helper()
	look := func(where string, b []byte) {
		if bytes.Contains(b, []byte(text)) {
			found = append(found, where)
		}
	}
	for where, command := range map[string]string{"the journal": "journalctl -a -o export", "a unit property": "systemctl show --all shiso-agent " + secretsUnit} {
		look(where, []byte(sh(t, command)))
	}
	processes, _ := filepath.Glob("/proc/[0-9]*")
	for _, p := range processes {
		for _, f := range []string{"/cmdline", "/environ"} {
			b, _ := os.ReadFile(p + f)
			look(p+f, b)
		}
	}
	for _, root := range []string{agentState, "/var/lib/shiso-jobs", "/etc", "/run", "/tmp", "/var/tmp", "/var/log", "/root"} {
		filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
			if err == nil && d.Type().IsRegular() {
				b, _ := os.ReadFile(p)
				look(p, b)
			}
			return nil
		})
	}
	return found
}

// staysOffTheDisk: neither a core file nor swap takes the memory of this running unit to the disk. The unit is
// read from systemd, and the limit of swap from the kernel too.
func staysOffTheDisk(t *testing.T, unit string) {
	t.Helper()
	if got := sh(t, "systemctl show -p LimitCORE -p MemorySwapMax "+unit+" | sort"); got != "LimitCORE=0\nMemorySwapMax=0" {
		t.Errorf("%s: %q", unit, got)
	}
	if got := sh(t, "cat /sys/fs/cgroup$(systemctl show -p ControlGroup --value "+unit+")/memory.swap.max"); got != "0" {
		t.Errorf("%s may use this much swap: %s", unit, got)
	}
}

func TestHost0Secrets(t *testing.T) {
	setUpSecrets(t)
	random := make([]byte, 16)
	rand.Read(random)
	password := "planted-" + hex.EncodeToString(random)
	var asked atomic.Int32
	shiso := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asked.Add(1)
		task, _ := strings.CutSuffix(strings.TrimPrefix(r.URL.Path, "/agent/v1/tasks/"), "/job-secrets")
		json.NewEncoder(w).Encode(map[string]any{"task_id": task, "values": map[string]string{"password": password}})
	}))
	defer shiso.Close()
	open := func() bool { info, err := os.Lstat(secretsPath); return err == nil && info.Mode().Perm() == 0o666 }
	const first, second = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"

	// The agent dies before the job has started.
	startAgent(t, shiso.URL, first)
	waitFor(t, "the socket", open)
	staysOffTheDisk(t, "shiso-agent.service") // it has the value now
	// The agent is this one process. Without --kill-who, systemd goes on to the list of its threads, where one that is
	// just ending can read as 0, and that is an input/output error to systemd 252, although the agent is dead.
	sh(t, "systemctl kill --kill-who=main -s KILL shiso-agent.service")
	waitFor(t, "the end of the agent", func() bool { out, _ := try("systemctl", "is-active", "shiso-agent.service"); return out == "failed" })
	if !open() {
		t.Error("the killed agent took its socket along: this test shows less than it says")
	}

	// A new start asks SHISO again. Somebody else comes before the job, and gets nothing.
	startAgent(t, shiso.URL, second)
	waitFor(t, "a request to SHISO", func() bool { return asked.Load() == 2 })
	var stranger net.Conn
	waitFor(t, "the socket", func() (ok bool) {
		var err error
		stranger, err = net.Dial("unix", secretsPath) // as root, whom the folder does not stop
		return err == nil
	})
	stranger.SetDeadline(time.Now().Add(10 * time.Second))
	if b, err := io.ReadAll(stranger); len(b) != 0 || err != nil {
		t.Errorf("another user read %d bytes, %v", len(b), err)
	}
	if can("nobody", "test -e "+secretsPath) {
		t.Error("any user of the server reaches the socket")
	}
	waitFor(t, "the job's word", func() bool { return jobSaid("got " + sum(password)) })
	staysOffTheDisk(t, secretsUnit)
	if at := places(t, password); len(at) != 0 { // the job still runs
		t.Errorf("the value is in %v", at)
	}
	waitFor(t, "the end of the task", func() bool { b, _ := os.ReadFile("/run/task.out"); return len(b) > 0 })
	if out, _ := os.ReadFile("/run/task.out"); !strings.HasSuffix(string(out), "\nsucceeded {\"result\":\"started\"}\n") { // after the log
		t.Errorf("the task ended with %s", out)
	}
	if left, _ := os.ReadDir(filepath.Dir(secretsPath)); len(left) != 0 {
		t.Errorf("left in the request folder: %v", left)
	}
	if at := places(t, password); len(at) != 0 {
		t.Errorf("afterwards the value is in %v", at)
	}
	// The search does find what is there: the task in the agent's journal, the job's word in systemd's.
	if at := strings.Join(places(t, second), " "); !strings.Contains(at, "journal.db") {
		t.Errorf("the search does not read the agent's journal: %s", at)
	}
	if at := strings.Join(places(t, sum(password)), " "); !strings.Contains(at, "the journal") {
		t.Errorf("the search does not read the journal: %s", at)
	}
}

// A job of root, and what the agent's user can put where the socket should be. /etc/shadow stands for
// what only root can read.
func TestHost0SecretsAJobOfRootReadsNothingElse(t *testing.T) {
	setUpSecrets(t)
	since := fmt.Sprintf(" --since=@%d", time.Now().Unix())
	os.WriteFile(secretsJob, []byte(unitForSecrets(t, "root")), 0o644)
	sh(t, "systemctl daemon-reload; chgrp root "+filepath.Dir(secretsPath))
	runs := 0
	refused := func(what string) {
		t.Helper()
		runs++
		began := time.Now()
		sh(t, "systemctl start "+secretsUnit)
		waitFor(t, "the job's word about "+what, func() bool {
			out, _ := try("journalctl", "-o", "cat", "-u", secretsUnit)
			return strings.Count(out, "refused: no secrets for this job") == runs
		})
		if time.Since(began) > 10*time.Second {
			t.Errorf("the job waited for %s", what)
		}
		waitFor(t, "the end of the job", func() bool { out, _ := try("systemctl", "is-active", secretsUnit); return out == "inactive" })
	}
	agent := func(script string) {
		t.Helper()
		if out, err := try("runuser", "-u", "shiso-agent", "--", "sh", "-c", "cd "+filepath.Dir(secretsPath)+" && rm -f secrets && "+script); err != nil {
			t.Fatalf("%s: %s", script, out)
		}
	}
	agent("ln -s /etc/shadow secrets")
	refused("a link to /etc/shadow")
	agent("mkfifo -m 666 secrets")
	refused("a pipe")
	agent("cp /etc/passwd secrets")
	refused("a file")
	agent("true")
	refused("nothing")
	ln, err := net.Listen("unix", secretsPath) // root's own: not the agent
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	os.Chmod(secretsPath, 0o666)
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			io.WriteString(c, `{"password":"from-somebody-else"}`)
			c.Close()
		}
	}()
	refused("the socket of another user")
	out := sh(t, "journalctl -a -o cat -u "+secretsUnit+since)
	if strings.Count(out, "refused: ") != runs {
		t.Errorf("not the output of these %d runs:\n%s", runs, out)
	}
	shadow, err := os.ReadFile("/etc/shadow")
	if err != nil || len(shadow) == 0 {
		t.Fatal("no /etc/shadow to look for")
	}
	for _, line := range strings.Fields(string(shadow)) {
		if strings.Contains(out, line) {
			t.Fatal("a line of /etc/shadow is in the job's output")
		}
	}
	for _, not := range []string{"/etc/shadow", "nologin", "somebody-else", "got "} {
		if strings.Contains(out, not) {
			t.Errorf("the job's output has %q:\n%s", not, out)
		}
	}
}
