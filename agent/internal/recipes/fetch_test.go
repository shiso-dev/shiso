package recipes

import (
	"context"
	"errors"
	"maps"
	"os"
	"os/user"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
)

const fetchUnit = "shiso-job-fetch-acme.service"

type fetchHost struct {
	*unitHost
	user string
}

func (h *fetchHost) say(run string, lines ...string) { h.unitHost.say(fetchUnit, run, lines...) }

func (h *fetchHost) SystemdShow(ctx context.Context, unit string, names ...string) (string, error) {
	text, err := h.unitHost.SystemdShow(ctx, unit, names...)
	return text + "User=" + h.user + "\n", err
}

func newFetch(t *testing.T) (*fetchHost, string, fetch.Request) {
	t.Helper()
	me, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	before := fetchUser
	fetchUser = func(int64) string { return me.Username }
	t.Cleanup(func() { fetchUser = before })
	folder, err := os.MkdirTemp("/tmp", "sr") // short: it holds a socket
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(folder) })
	h := &fetchHost{unitHost: newUnit(), user: me.Username}
	h.say(runB, `{"v":1,"event":"failed","error":"size"}`) // an earlier run
	return h, folder, fetch.Request{ID: runA, Environment: 7, Repository: "git@h:a.git", Branch: "main", Commit: strings.Repeat("c", 40), Repositories: []string{"git@h:a.git", "https://h/b", "git@h:c.git"}, Gigabytes: 5, Minutes: 30}
}

func startFetch(h JobHost, folder string, r fetch.Request, keys map[string]string) (map[string]any, error) {
	return StartFetch(context.Background(), h, fetchUnit, folder, r, func(context.Context) (map[string]string, error) {
		if keys == nil {
			return nil, errors.New("asked for keys")
		}
		return keys, nil
	}, 300*time.Millisecond, time.Millisecond)
}

func TestAFetchStartsAndGetsItsKeys(t *testing.T) {
	h, folder, r := newFetch(t)
	keys := map[string]string{"KEY_1": "planted-one", "KEY_2": "planted-two"}
	taken := make(chan map[string]string, 1)
	h.onStart = func(*unitHost) {
		text, err := os.ReadFile(folder + "/" + fetch.RequestFile)
		if err != nil || string(text) != r.Text() {
			t.Errorf("the request is %q, %v", text, err)
		}
		// The job is another user of the group that may enter the folder.
		if info, err := os.Stat(folder + "/" + fetch.RequestFile); err != nil || info.Mode().Perm() != 0o644 {
			t.Errorf("the request has another mode: %v", err)
		}
		h.state = "active"
		h.say(runA, `{"v":1,"event":"started","id":"`+r.ID+`"}`)
		go func() {
			got, _ := secrets.Take(folder, h.user, "KEY_1", "KEY_2")
			taken <- got
		}()
	}
	out, err := startFetch(h, folder, r, keys)
	if err != nil || out["result"] != "started" || out["invocation_id"] != runA || out["cursor"] != "2" || len(out) != 3 {
		t.Fatalf("got %v, %v", out, err)
	}
	if got := <-taken; !maps.Equal(got, keys) {
		t.Errorf("the job got %d keys", len(got))
	}
	entries, _ := os.ReadDir(folder)
	if len(entries) != 1 {
		t.Errorf("the folder holds %v", entries)
	}
	if text, _ := os.ReadFile(folder + "/" + fetch.RequestFile); strings.Contains(string(text), "planted") {
		t.Error("a key is in the request")
	}
}

// A job that refuses the request takes no keys. Its own words are the answer to the next question.
func TestAFetchThatEndsAtOnceIsStarted(t *testing.T) {
	h, folder, r := newFetch(t)
	h.onStart = func(*unitHost) {
		h.say(runA, `{"v":1,"event":"started","id":"`+r.ID+`"}`, `{"v":1,"event":"failed","error":"not_allowed","repository":2}`)
	}
	begin := time.Now()
	out, err := startFetch(h, folder, r, map[string]string{"KEY_1": "a", "KEY_2": "b"})
	if err != nil || out["result"] != "started" || time.Since(begin) > 10*time.Second {
		t.Fatalf("got %v, %v after %s", out, err, time.Since(begin))
	}
	if entries, _ := os.ReadDir(folder); len(entries) != 1 { // or somebody could still ask for the keys
		t.Errorf("the folder holds %v", entries)
	}
	got, err := FetchStatus(context.Background(), h, fetchUnit, runA, out["cursor"].(string), time.Millisecond)
	if err != nil || got["state"] != "failed" || got["error"] != "not_allowed" || got["repository"] != int64(2) {
		t.Errorf("got %v, %v", got, err)
	}
}

func TestAFetchWithoutKeysAsksForNone(t *testing.T) {
	h, folder, r := newFetch(t)
	r.Repository, r.Repositories = "https://h/b", []string{"https://h/b"}
	h.onStart = func(*unitHost) { h.say(runA, `{"v":1,"event":"started","id":"`+r.ID+`"}`) }
	if out, err := startFetch(h, folder, r, nil); err != nil || out["result"] != "started" {
		t.Errorf("got %v, %v", out, err)
	}
}

func TestAFetchThatMayNotStart(t *testing.T) {
	keys := map[string]string{"KEY_1": "a", "KEY_2": "b"}
	h, folder, r := newFetch(t)
	h.user = "shiso-fetch-8"
	if out, err := startFetch(h, folder, r, keys); err == nil || out["error"] != notAllowed || len(h.verbs) > 0 {
		t.Errorf("the job of another environment: %v, %v", out, err)
	}
	h, folder, r = newFetch(t)
	h.state = "active"
	if out, err := startFetch(h, folder, r, keys); err == nil || out["error"] != "busy" || len(h.verbs) > 0 {
		t.Errorf("one that runs: %v, %v", out, err)
	}
	h, folder, r = newFetch(t)
	if _, err := startFetch(h, folder, r, map[string]string{"KEY_1": "a"}); err == nil || len(h.verbs) > 0 {
		t.Errorf("a key is missing: %v", err)
	}
	h, folder, r = newFetch(t)
	h.onStart = func(*unitHost) { h.say(runA, `{"v":1,"event":"failed","error":"bad_request"}`) }
	if out, err := startFetch(h, folder, r, keys); err == nil || out["error"] != "bad_request" || out["may_run"] != nil {
		t.Errorf("a request that the job cannot read: %v, %v", out, err)
	}
	h, folder, r = newFetch(t)
	r.Repository, r.Repositories = "https://h/b", []string{"https://h/b"} // or it would only wait for its keys
	h.onStart = func(*unitHost) {
		h.state = "active"
		h.say(runA, `{"v":1,"event":"started","id":"`+runB+`"}`)
	}
	if out, err := startFetch(h, folder, r, keys); err == nil || out["may_run"] != true {
		t.Errorf("a run that answers another request: %v, %v", out, err)
	}
	h, folder, r = newFetch(t)
	h.answer = errors.New("no")
	if out, err := startFetch(h, folder, r, keys); err == nil || out["may_run"] != nil {
		t.Errorf("systemd refused: %v, %v", out, err)
	}
}

func TestTheStateOfAFetch(t *testing.T) {
	started := `{"v":1,"event":"started","id":"` + runA + `"}`
	for name, c := range map[string]struct {
		state, result string
		lines         []string
		want          map[string]any
	}{
		"running":              {"active", "success", nil, map[string]any{"state": "running"}},
		"ready":                {"inactive", "success", []string{`{"v":1,"event":"done","result":"ready","files":3,"bytes":9}`}, map[string]any{"state": "done", "result": "ready", "files": int64(3), "bytes": int64(9)}},
		"a submodule":          {"failed", "exit-code", []string{`{"v":1,"event":"failed","error":"submodule_in_submodule","folder":"OCA/web","inner":"x"}`}, map[string]any{"state": "failed", "error": "submodule_in_submodule", "folder": "OCA/web", "inner": "x"}},
		"without a word":       {"failed", "exit-code", nil, map[string]any{"state": "failed", "error": "ended_without_result"}},
		"systemd's time limit": {"failed", "timeout", nil, map[string]any{"state": "failed", "error": "time_limit"}},
		"out of memory":        {"failed", "oom-kill", []string{`{"v":1,"event":"failed","error":"failed"}`}, map[string]any{"state": "failed", "error": "memory_limit"}},
		"something else":       {"failed", "exit-code", []string{"fatal: Authentication failed for 'x'", `{"v":1,"event":"done","result":"ready","x":1}`}, map[string]any{"state": "failed", "error": "ended_without_result"}},
	} {
		h, _, _ := newFetch(t)
		h.state, h.result = c.state, c.result
		h.say(runA, append([]string{started}, c.lines...)...)
		got, err := FetchStatus(context.Background(), h, fetchUnit, runA, "2", time.Millisecond)
		delete(got, "cursor")
		c.want["invocation_id"] = runA
		if err != nil || !maps.Equal(got, c.want) {
			t.Errorf("%s: got %v, %v", name, got, err)
		}
	}
	h, _, _ := newFetch(t)
	h.state = "active"
	h.say(runA, started)
	h.say(runB, started, `{"v":1,"event":"done","result":"ready"}`)
	if got, err := FetchStatus(context.Background(), h, fetchUnit, runA, "2", time.Millisecond); err != nil || got["state"] != "failed" || got["error"] != "ended_without_result" {
		t.Errorf("the end of another run counts: %v, %v", got, err)
	}
}

// What a client's add-on or a recipe of the platform says can never start a fetch: it is a task type of its own.
func TestNoRecipeStartsAFetch(t *testing.T) {
	for _, name := range []string{"core.fetch.start", "core.fetch.status"} {
		if _, there := blocks.Lookup(name); there {
			t.Errorf("%s is a block that a recipe can use", name)
		}
		if _, err := blocks.VetPlatformRecipe(name, []blocks.Step{{Block: "service.start", Args: map[string]any{"unit": fetchUnit}}}); err == nil {
			t.Errorf("a recipe can call itself %s", name)
		}
	}
}
