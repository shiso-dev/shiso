package helper

import (
	"context"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestDockerTargetAllowList(t *testing.T) {
	id := strings.Repeat("ab12", 3)               // 12 hex characters
	long := strings.Repeat("0123456789abcdef", 4) // 64
	good := []string{
		"/version", "/info", "/containers/json", "/containers/json?all=true", "/containers/json?all=0",
		"/containers/" + id + "/json", "/containers/" + long + "/json",
	}
	bad := []string{
		"", "/", "/v1.43/version", "/version/", "/version?x=1", "/info?all=true", "//version",
		"/containers", "/containers/json?all=yes", "/containers/json?all=true&limit=1", "/containers/json?limit=1",
		"/containers/json?", "/containers/" + id + "/json?size=1", "/containers/" + id[:11] + "/json",
		"/containers/" + long + "a/json", "/containers/ABCDEF123456/json", "/containers/" + id + "/logs",
		"/containers/" + id + "/json/../../exec", "/containers/../version", "/containers/%2e%2e/json",
		"/containers/" + id + "/start", "/images/json", "/exec/abc/start", "/version\n", "/version%0a",
		"http://evil/version", "/containers/json#frag", "/networks", "/volumes", "/system/df",
	}
	for _, p := range good {
		if _, _, ok := dockerTarget(p); !ok {
			t.Errorf("%q should be allowed", p)
		}
	}
	for _, p := range bad {
		if _, _, ok := dockerTarget(p); ok {
			t.Errorf("%q should be refused", p)
		}
	}
}

// fakeDocker serves on a unix socket and records every request it receives.
type fakeDocker struct {
	socket string
	mu     sync.Mutex
	seen   []string
}

func startFakeDocker(t *testing.T, handler http.HandlerFunc) *fakeDocker {
	t.Helper()
	f := &fakeDocker{socket: filepath.Join(t.TempDir(), "docker.sock")}
	ln, err := net.Listen("unix", f.socket)
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		f.seen = append(f.seen, r.Method+" "+r.URL.RequestURI())
		f.mu.Unlock()
		handler(w, r)
	})}
	go srv.Serve(ln)
	t.Cleanup(func() { srv.Close() })
	return f
}

func (f *fakeDocker) requests() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.seen...)
}

func TestDockerGetSendsOnlyAGetOfTheValidatedPath(t *testing.T) {
	f := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) { w.Write([]byte(`{"ok":1}`)) })
	resp := dockerGet(context.Background(), f.socket, Request{Type: TypeDockerGet, Path: "/containers/json?all=true"})
	if !resp.OK || resp.Status != 200 || string(resp.Data) != `{"ok":1}` {
		t.Fatalf("response %+v", resp)
	}
	if got := f.requests(); len(got) != 1 || got[0] != "GET /containers/json?all=true" {
		t.Fatalf("Docker saw %q", got)
	}
}

func TestDockerGetRefusesWithoutTouchingDocker(t *testing.T) {
	f := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) {})
	for _, req := range []Request{
		{Path: "/version", Method: "POST"},
		{Path: "/version", Method: "get"},
		{Path: "/version", Method: "DELETE"},
		{Path: "/containers/create"},
		{Path: "/containers/json?all=true&filters=x"},
		{Path: "/v1.43/info"},
	} {
		resp := dockerGet(context.Background(), f.socket, req)
		if resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", req, resp)
		}
	}
	if got := f.requests(); len(got) != 0 {
		t.Fatalf("Docker received %q", got)
	}
}

func TestDockerResponseOverTheCapIsRefusedNotTruncated(t *testing.T) {
	f := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(strings.Repeat("x", MaxDockerBytes+1)))
	})
	resp := dockerGet(context.Background(), f.socket, Request{Path: "/info"})
	if resp.OK || resp.Error != CodeTooLarge {
		t.Fatalf("%+v", resp)
	}
}

func TestDockerRedirectIsNotFollowedAndErrorsAreReported(t *testing.T) {
	f := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "/containers/create", http.StatusFound)
	})
	resp := dockerGet(context.Background(), f.socket, Request{Path: "/info"})
	if !resp.OK || resp.Status != http.StatusFound {
		t.Fatalf("%+v", resp)
	}
	if got := f.requests(); len(got) != 1 {
		t.Fatalf("redirect followed: %q", got)
	}
	gone := dockerGet(context.Background(), filepath.Join(t.TempDir(), "none.sock"), Request{Path: "/info"})
	if gone.OK || gone.Error != CodeUnavailable {
		t.Fatalf("%+v", gone)
	}
}

func TestDockerTimeoutComesFromTheContext(t *testing.T) {
	f := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) { time.Sleep(2 * time.Second) })
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	start := time.Now()
	resp := dockerGet(ctx, f.socket, Request{Path: "/info"})
	if resp.OK || time.Since(start) > time.Second {
		t.Fatalf("%+v after %v", resp, time.Since(start))
	}
}
