//go:build realdocker

package recipes

// Real-Docker check of the core.service recipes through the real helper and a real Docker Engine
// (M06-7, brief Do 7). Needs a Docker socket and an image with sh: run with
//   REALDOCKER_IMAGE=shiso-host-debian:local go test -tags realdocker -run Real -v ./internal/recipes
// It makes throwaway containers named shiso-test-* and removes them. Never run it on a host with
// client data it could touch: it only touches the containers it creates.

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/logs"
)

const engine = "/var/run/docker.sock"

func api(t *testing.T, method, path string, body any) (int, []byte) {
	t.Helper()
	client := &http.Client{Transport: &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "unix", engine)
	}}}
	var rd io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rd = bytes.NewReader(b)
	}
	req, _ := http.NewRequest(method, "http://docker"+path, rd)
	req.Header.Set("Content-Type", "application/json")
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	out, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, out
}

// container starts a throwaway container running script and returns its full ID.
func container(t *testing.T, name, script string) string {
	t.Helper()
	api(t, "DELETE", "/containers/"+name+"?force=true", nil)
	code, out := api(t, "POST", "/containers/create?name="+name, map[string]any{
		"Image": os.Getenv("REALDOCKER_IMAGE"), "Cmd": []string{"sh", "-c", script}, "Env": []string{"PASSWORD=hunter2-not-in-output"},
	})
	if code != 201 {
		t.Fatalf("create %d %s", code, out)
	}
	var made struct{ Id string }
	json.Unmarshal(out, &made)
	t.Cleanup(func() { api(t, "DELETE", "/containers/"+made.Id+"?force=true", nil) })
	if code, out := api(t, "POST", "/containers/"+made.Id+"/start", nil); code != 204 {
		t.Fatalf("start %d %s", code, out)
	}
	return made.Id
}

// helperHost runs the real helper server over the real Engine; allowed are container names, on
// the control list only.
func helperHost(t *testing.T, allowed ...string) helper.Client {
	t.Helper()
	return helperWith(t, helper.Config{AllowContainers: allowed})
}

func helperWith(t *testing.T, cfg helper.Config) helper.Client {
	t.Helper()
	cfg.DockerSocket, cfg.AgentUser = engine, "x"
	srv := helper.NewServer(cfg, "t", 1, slog.New(slog.NewTextHandler(io.Discard, nil)))
	srv.Peer = func(net.Conn) (helper.Cred, error) { return helper.Cred{UID: 1}, nil }
	sock := filepath.Join(t.TempDir(), "h.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	go srv.Serve(ctx, ln)
	t.Cleanup(cancel)
	return helper.Client{Socket: sock, Timeout: 40 * time.Second}
}

func ctl(h helper.Client, action, name string) (map[string]any, error) {
	return Service(context.Background(), h, action, map[string]any{"container": name}, 40*time.Second, 500*time.Millisecond, nil)
}

func TestRealCleanRestartStopAndStart(t *testing.T) {
	container(t, "shiso-test-clean", "sleep 600")
	const id = "shiso-test-clean"
	h := helperHost(t, id)
	out, err := ctl(h, "restart", id)
	if err != nil || out["result"] != "restarted" || out["before"].(map[string]any)["since"] == out["after"].(map[string]any)["since"] {
		t.Fatalf("restart: %v %v", out, err)
	}
	if out, err = ctl(h, "stop", id); err != nil || out["result"] != "stopped" || out["after"].(map[string]any)["state"] != "exited" {
		t.Fatalf("stop: %v %v", out, err)
	}
	if out, err = ctl(h, "stop", id); err != nil || !strings.Contains(out["result"].(string), "already stopped") {
		t.Fatalf("stop again: %v %v", out, err)
	}
	if out, err = ctl(h, "start", id); err != nil || out["result"] != "started" || out["after"].(map[string]any)["state"] != "running" {
		t.Fatalf("start: %v %v", out, err)
	}
	if strings.Contains(strings.Join([]string{toJSON(out)}, ""), "hunter2") {
		t.Fatal("the container's environment leaked into the output")
	}
}

// A restart whose start fails (the process exits the second time it runs) ends as a failure with
// the real state, never as a success.
func TestRealRestartThatFailsAfterTheStop(t *testing.T) {
	const id = "shiso-test-bad"
	container(t, id, "if [ -e /tmp/seen ]; then exit 3; fi; touch /tmp/seen; sleep 600")
	h := helperHost(t, id)
	out, err := ctl(h, "restart", id)
	if err == nil || out["result"] != nil || out["after"].(map[string]any)["state"] != "exited" {
		t.Fatalf("%v %v", out, err)
	}
	t.Logf("reported: %v / after: %v", err, out["after"])
}

func TestRealContainerNotAdoptedIsRefusedAtTheHelper(t *testing.T) {
	id := container(t, "shiso-test-other", "sleep 600")
	h := helperHost(t) // nothing adopted
	if _, err := ctl(h, "stop", "shiso-test-other"); err == nil || !strings.Contains(err.Error(), "refused") {
		t.Fatalf("%v", err)
	}
	if code, body := api(t, "GET", "/containers/"+id+"/json", nil); code != 200 || !strings.Contains(string(body), `"Running":true`) {
		t.Fatalf("the container was touched: %d", code)
	}
}

// Container logs by name against a real Engine: read, stopped, not listed,
// by ID, not controllable, and recreated under the same name.
func TestRealContainerLogsByName(t *testing.T) {
	const name = "shiso-test-log"
	id := container(t, name, "echo 'one password=hunter2supersecret'; echo two >&2")
	h := helperWith(t, helper.Config{AllowLogContainers: []string{name, id[:12]}})
	r := logs.Reader{Backend: logs.HelperBackend{Client: h}, Limits: logs.DefaultLimits()}
	q := logs.Query{Kind: logs.KindContainer, Ref: name, Limit: 10}
	read := func(want int) logs.Reply {
		t.Helper()
		for i := 0; ; i++ {
			rep, err := r.Read(context.Background(), q)
			if err != nil {
				t.Fatal(err)
			}
			if len(rep.Lines) >= want {
				return rep
			}
			if i == 40 {
				t.Fatalf("%d lines, want %d: %+v", len(rep.Lines), want, rep)
			}
			time.Sleep(250 * time.Millisecond)
		}
	}
	rep := read(2) // the container has exited by now, or will at once
	if s := toJSON(rep); strings.Contains(s, "hunter2") || !strings.Contains(s, "[redacted]") || !strings.Contains(s, "two") {
		t.Fatal(s)
	}
	for _, ref := range []string{id, id[:12], id[:20], "shiso-test-unlisted"} { // also an ID prefix that is on the list
		if _, err := r.Read(context.Background(), logs.Query{Kind: logs.KindContainer, Ref: ref, Limit: 10}); err == nil || !strings.Contains(err.Error(), "refused") {
			t.Errorf("%s: %v", ref, err)
		}
	}
	if _, err := h.ContainerAction(context.Background(), "start", name); err == nil || !strings.Contains(err.Error(), "refused") {
		t.Errorf("a container on the log list was started: %v", err)
	}
	q.Cursor = rep.Cursor
	if rep = read(0); rep.Rotated || len(rep.Lines) != 0 {
		t.Fatalf("nothing new was written: %+v", rep)
	}
	container(t, name, "echo three")
	if rep = read(1); !rep.Rotated || !strings.Contains(toJSON(rep), "three") {
		t.Fatalf("recreated under the same name: %+v", rep)
	}
}

func toJSON(v any) string { b, _ := json.Marshal(v); return string(b) }
