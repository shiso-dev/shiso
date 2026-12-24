package taskrun

import (
	"bytes"
	"context"
	"errors"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/journal"
)

const plantedValue = "planted-7f3c0b1e-value"

// asking is a task type that needs the secrets of its task, as the start of a job does.
func asking(got *[]string, wait chan struct{}) map[string]Type {
	return map[string]Type{"test.start": {Name: "test.start", Version: 1, Mutation: true, Timeout: 10 * time.Second,
		ValidateArgs: noArgs,
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			values, err := rc.Secrets(ctx)
			if err != nil {
				return nil, err
			}
			*got = append(*got, values["password"])
			if wait != nil {
				<-wait
			}
			return map[string]any{"result": "started"}, nil
		}}}
}

func TestAStartGetsTheSecretsOfItsOwnTaskAndTheyStayInMemory(t *testing.T) {
	var got, asked []string
	var log bytes.Buffer
	r := newRig(t, func(c *Config) {
		c.Types = asking(&got, nil)
		c.Log = slog.New(slog.NewTextHandler(&log, &slog.HandlerOptions{Level: slog.LevelDebug}))
		c.Secrets = func(_ context.Context, taskID string) (map[string]string, error) {
			asked = append(asked, taskID)
			return map[string]string{"password": plantedValue}, nil
		}
	})
	r.handle(opts{n: 1, typ: "test.start", args: map[string]any{}, gen: 1})
	r.settled(1)
	r.e.Wait(5 * time.Second)
	want(t, r.states(1), "accepted", "started", "succeeded")
	if len(asked) != 1 || asked[0] != uid(1) || len(got) != 1 || got[0] != plantedValue {
		t.Fatalf("asked for %v, got %d values", asked, len(got))
	}
	if bytes.Contains(log.Bytes(), []byte(plantedValue)) {
		t.Error("the value is in the log")
	}
	files := 0
	filepath.WalkDir(r.dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, err := os.ReadFile(p)
		if bytes.Contains(b, []byte(plantedValue)) {
			t.Errorf("the value is in %s", d.Name())
		}
		if bytes.Contains(b, []byte(uid(1))) { // the search can find what is there
			files++
		}
		return err
	})
	if files == 0 {
		t.Error("the search did not read the journal")
	}
}

func TestARefusalEndsTheStart(t *testing.T) {
	var got []string
	r := newRig(t, func(c *Config) {
		c.Types = asking(&got, nil)
		c.Secrets = func(context.Context, string) (map[string]string, error) { return nil, errors.New("no secrets") }
	})
	r.handle(opts{n: 1, typ: "test.start", args: map[string]any{}, gen: 1})
	r.settled(1)
	want(t, r.states(1), "accepted", "started", "failed/execution_error")
	if len(got) != 0 {
		t.Fatal("it went on without them")
	}
}

// The agent died: a start it had only accepted asks again when it is back. One it had begun is never run a
// second time, and the new start that a person asks for is a task of its own, with an answer of its own.
func TestAStartAfterTheAgentDiedAsksAgain(t *testing.T) {
	var got, asked []string
	answers := func(c *Config) {
		c.Types = asking(&got, nil)
		c.Secrets = func(_ context.Context, taskID string) (map[string]string, error) {
			asked = append(asked, taskID)
			return map[string]string{"password": plantedValue}, nil
		}
	}
	r := newRig(t, answers)
	for n := 1; n <= 2; n++ {
		o := opts{n: n, typ: "test.start", args: map[string]any{}, gen: 1, resource: "host:" + string(rune('0'+n))}
		env, err := ParseEnvelope(o.envelope())
		if err != nil {
			t.Fatal(err)
		}
		if _, _, err := r.j.Accept(journal.New{TaskID: env.TaskID, Type: env.Type, Resource: env.Resource, ArgsSHA256: env.ArgsSHA256,
			AuthorityRef: env.AuthorityRef, Generation: env.Generation, Mutation: true, ExpiresAt: env.ExpiresAt, Envelope: o.envelope()}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := r.j.Start(uid(2), epoch); err != nil {
		t.Fatal(err)
	}
	r.build(answers)
	if err := r.e.Recover(); err != nil {
		t.Fatal(err)
	}
	r.settled(1)
	want(t, r.states(2), "accepted", "started", "failed/interrupted")
	r.handle(opts{n: 3, typ: "test.start", args: map[string]any{}, gen: 2, resource: "host:2"})
	r.settled(3)
	r.e.Wait(5 * time.Second)
	want(t, asked, uid(1), uid(3))
	if len(got) != 2 {
		t.Fatalf("%d starts got the values", len(got))
	}
}
