package agentcmd

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	bolt "go.etcd.io/bbolt"

	"github.com/shiso-dev/shiso/agent/internal/journal"
	"github.com/shiso-dev/shiso/agent/internal/state"
	"github.com/shiso-dev/shiso/agent/internal/taskrun"
)

const installScript = "../../../platform/fleet/agents/scripts/install.sh"

// OPS-16: the grace a stopping agent gives running tasks covers the longest task type.
func TestShutdownGraceCoversTheLongestTaskType(t *testing.T) {
	if longest := taskrun.LongestTimeout(taskrun.Registry()); shutdownGrace < longest {
		t.Fatalf("shutdownGrace = %v, shorter than the longest task type (%v)", shutdownGrace, longest)
	}
}

// OPS-16: systemd must not kill the agent before the grace and the final report are over.
func TestTheAgentUnitStopTimeoutOutlastsTheShutdownGrace(t *testing.T) {
	text, err := os.ReadFile(installScript)
	if err != nil {
		t.Fatal(err)
	}
	unit := string(text)
	i := strings.Index(unit, "ExecStart=/usr/local/bin/shiso-agent run ")
	if i < 0 {
		t.Fatal("the agent unit is not in install.sh")
	}
	end := strings.Index(unit[i:], "\n[")
	if end < 0 {
		end = len(unit) - i
	}
	m := regexp.MustCompile(`(?m)^TimeoutStopSec=(\d+)(s|min)?$`).FindStringSubmatch(unit[i : i+end])
	if m == nil {
		t.Fatal("the agent unit sets no TimeoutStopSec; systemd's 90 s default is shorter than a restart task")
	}
	n, _ := time.ParseDuration(m[1] + map[string]string{"": "s", "s": "s", "min": "m"}[m[2]])
	if need := shutdownGrace + 10*time.Second; n < need { // 5 s report flush plus margin
		t.Fatalf("TimeoutStopSec = %v, need at least %v", n, need)
	}
}

// OPS-9: a key older than the age limit (180 days) is rotated by the running agent itself.
func TestARunningAgentRotatesAKeyOlderThanTheAgeLimit(t *testing.T) {
	b := newBox(t)
	b.enroll()
	old := b.key()
	aged := time.Now().Add(-200 * 24 * time.Hour)
	if err := os.Chtimes(b.cfg.KeyPath, aged, aged); err != nil {
		t.Fatal(err)
	}
	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/keys/rotate") >= 1 })
	waitFor(t, func() bool { return b.stub.count("/agent/v1/tasks/next") >= 3 })
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("run ended with %v", err)
	}
	if old.Equal(b.key()) || b.stub.platformKey() != state.PublicKey(b.key()) {
		t.Fatal("the key file and the platform must hold the new key")
	}
	if fi, _ := os.Stat(b.cfg.KeyPath); time.Since(fi.ModTime()) > time.Hour {
		t.Fatal("the new key must be fresh, or the agent rotates on every start")
	}
}

func TestARunningAgentKeepsAKeyYoungerThanTheAgeLimit(t *testing.T) {
	b := newBox(t)
	b.enroll()
	aged := time.Now().Add(-100 * 24 * time.Hour)
	if err := os.Chtimes(b.cfg.KeyPath, aged, aged); err != nil {
		t.Fatal(err)
	}
	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/tasks/next") >= 3 })
	cancel()
	<-done
	if n := b.stub.count("/agent/v1/keys/rotate"); n != 0 {
		t.Fatalf("a 100-day-old key was rotated (%d requests)", n)
	}
}

// OPS-7: when it starts, the agent prunes settled journal entries older than 7 days and nothing else.
func TestARunningAgentPrunesTheJournalOfOldSettledEntries(t *testing.T) {
	b := newBox(t)
	b.enroll()
	path := filepath.Join(b.cfg.StateDir, JournalFile)
	j, err := journal.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	settle := func(id string, gen uint64, finish bool) {
		n := journal.New{TaskID: id, Type: "noop.marker", Resource: "host:1", ArgsSHA256: "h-" + id, Generation: gen,
			Mutation: true, ExpiresAt: time.Now().Add(time.Hour), Envelope: []byte(`{}`)}
		if _, _, err := j.Accept(n); err != nil {
			t.Fatal(err)
		}
		if _, err := j.Start(id, time.Now()); err != nil {
			t.Fatal(err)
		}
		if !finish {
			return
		}
		if _, err := j.Finish(id, journal.Succeeded, []byte(`{}`), ""); err != nil {
			t.Fatal(err)
		}
		e, _ := j.Get(id)
		for _, tr := range e.Transitions {
			if err := j.Ack(id, tr.Seq, false); err != nil {
				t.Fatal(err)
			}
		}
	}
	settle("old-settled", 4, true)
	settle("old-running", 5, false)
	settle("new-settled", 6, true)
	j.Close()
	backdate(t, path, "old-settled", 8*24*time.Hour)
	backdate(t, path, "old-running", 8*24*time.Hour)

	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/tasks/next") >= 3 })
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("run ended with %v", err)
	}
	entries, _, err := journal.ReadAll(path)
	if err != nil {
		t.Fatal(err)
	}
	var ids []string
	for _, e := range entries {
		ids = append(ids, e.TaskID)
	}
	if got := strings.Join(ids, ","); got != "old-running,new-settled" {
		t.Fatalf("journal holds %q; want the unfinished old task and the recent settled one", got)
	}
	j, err = journal.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	if g, _ := j.MaxGeneration("host:1"); g != 6 {
		t.Fatalf("the fencing generation is %d after the prune; it must not move", g)
	}
}

// backdate moves every transition of one entry into the past, in the file itself.
func backdate(t *testing.T, path, taskID string, by time.Duration) {
	t.Helper()
	db, err := bolt.Open(path, 0o600, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	err = db.Update(func(tx *bolt.Tx) error {
		tasks := tx.Bucket([]byte("tasks"))
		var e journal.Entry
		if err := json.Unmarshal(tasks.Get([]byte(taskID)), &e); err != nil {
			return err
		}
		for i := range e.Transitions {
			e.Transitions[i].At = e.Transitions[i].At.Add(-by)
		}
		raw, err := json.Marshal(e)
		if err != nil {
			return err
		}
		return tasks.Put([]byte(taskID), raw)
	})
	if err != nil {
		t.Fatal(err)
	}
}
