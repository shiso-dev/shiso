package helper

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// Containers are allowed by name: allow_log_containers for docker.logs and
// allow_containers for docker.restart|start|stop. The helper resolves the name on every request.

const (
	idA = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	idB = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"
	idC = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
)

// namesMu guards the map given to startEngine: a test changes it to recreate a container.
var namesMu sync.Mutex

// startEngine is a Docker Engine with these containers (name to full ID). Like the real one its
// inspect takes a full ID, a name or an ID prefix, in that order. Every other request goes to rest.
func startEngine(t *testing.T, names map[string]string, rest http.HandlerFunc) *fakeDocker {
	t.Helper()
	return startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) {
		ref, inspect := strings.CutSuffix(strings.TrimPrefix(r.URL.Path, "/containers/"), "/json")
		if !inspect {
			rest(w, r)
			return
		}
		namesMu.Lock()
		defer namesMu.Unlock()
		for _, match := range []func(name, id string) bool{
			func(_, id string) bool { return id == ref },
			func(name, _ string) bool { return name == ref },
			func(_, id string) bool { return strings.HasPrefix(id, ref) },
		} {
			for name, id := range names {
				if match(name, id) {
					json.NewEncoder(w).Encode(map[string]any{"Id": id, "Name": "/" + name, "State": map[string]any{"Status": "exited"},
						"Config": map[string]any{"Env": []string{"PASSWORD=hunter2"}}})
					return
				}
			}
		}
		w.WriteHeader(http.StatusNotFound)
	})
}

func noContent(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusNoContent) }

// server is a helper with these two lists over the fake Engine.
func server(sock string, logs, control []string) *Server {
	return NewServer(Config{DockerSocket: sock, AllowLogContainers: logs, AllowContainers: control}, "t", 1, nil)
}

var controlTypes = []string{TypeDockerRestart, TypeDockerStart, TypeDockerStop}

func ask(s *Server, typ, container string) Response {
	req := Request{Type: typ, Container: container}
	if typ == TypeDockerLogs {
		req.Limit = 10
	}
	return s.dispatch(context.Background(), req)
}

// The two lists are apart: a database container whose log may be read cannot be stopped.
func TestTheLogListAndTheControlListAreApart(t *testing.T) {
	f := startEngine(t, map[string]string{"acme-db-1": idA, "acme-odoo-1": idB}, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		w.Write([]byte("line"))
	})
	s := server(f.socket, []string{"acme-db-1"}, []string{"acme-odoo-1"})
	if r := ask(s, TypeDockerLogs, "acme-db-1"); !r.OK || string(r.Data) != "line" {
		t.Fatalf("a listed container's log: %+v", r)
	}
	if r := ask(s, TypeDockerLogs, "acme-odoo-1"); r.Error != CodeRefused {
		t.Errorf("control only, yet its log was read: %+v", r)
	}
	for _, typ := range controlTypes {
		if r := ask(s, typ, "acme-db-1"); r.Error != CodeRefused {
			t.Errorf("%s of a container on the log list only: %+v", typ, r)
		}
		if r := ask(s, typ, "acme-odoo-1"); !r.OK {
			t.Errorf("%s of a container on the control list: %+v", typ, r)
		}
	}
	for _, got := range f.requests() {
		if strings.HasPrefix(got, "POST") && !strings.HasPrefix(got, "POST /containers/"+idB+"/") {
			t.Errorf("Docker saw %q", got)
		}
	}
}

// Names not on the list, full IDs and prefixes (of an allowed or another client's container) and
// unsafe names are refused before Docker is asked; an empty list allows nothing.
func TestOnlyANameOnTheListReachesDocker(t *testing.T) {
	f := startEngine(t, map[string]string{"acme-odoo-1": idA, "other-odoo-1": idB}, noContent)
	bad := []string{"other-odoo-1", idA, idA[:12], idB, idB[:12], "/acme-odoo-1", "acme-odoo-1/", "acme-odoo-1/json", "acme-odoo-1?x=1", "acme-odoo-1#", "../acme-odoo-1",
		"acme%2dodoo-1", "acme-odoo-1 ", "acme-odoo-1\n", "ACME-odoo-1", "acme-odoo", "-acme-odoo-1", ".", "..", "", strings.Repeat("a", 129)}
	list := []string{"acme-odoo-1"}
	for _, s := range []*Server{server(f.socket, list, list), server(f.socket, bad, bad)} { // the second: what config refuses is refused again per request
		for _, typ := range append([]string{TypeDockerLogs}, controlTypes...) {
			for _, name := range bad {
				if s.logs.allowContainers[0] == bad[0] && ValidContainerName(name) {
					continue
				}
				if r := ask(s, typ, name); r.Error != CodeRefused {
					t.Errorf("%s %q: %+v", typ, name, r)
				}
			}
		}
	}
	empty := server(f.socket, nil, nil)
	for _, typ := range append([]string{TypeDockerLogs}, controlTypes...) {
		if r := ask(empty, typ, "acme-odoo-1"); r.Error != CodeRefused {
			t.Errorf("empty list, %s: %+v", typ, r)
		}
	}
	if got := f.requests(); len(got) != 0 {
		t.Fatalf("Docker was asked: %q", got)
	}
}

// The Engine also takes IDs and prefixes, so an entry that is one (a file from before names, or a
// name of hex letters) could point at any container: the Name it returns must be the entry itself.
func TestTheEnginesNameMustBeTheAllowedName(t *testing.T) {
	list := []string{idA, idA[:12], "fedcba987654"}
	f := startEngine(t, map[string]string{"acme-odoo-1": idA, "other-db-1": idB}, noContent)
	s := server(f.socket, list, list)
	for _, name := range list {
		for _, typ := range append([]string{TypeDockerLogs}, controlTypes...) {
			if r := ask(s, typ, name); r.Error != CodeRefused || strings.Contains(r.Message, "hunter2") {
				t.Errorf("%s %q: %+v", typ, name, r)
			}
		}
	}
	for _, got := range f.requests() {
		if !strings.HasSuffix(got, "/json") {
			t.Errorf("Docker acted: %q", got)
		}
	}
	for _, body := range []string{`{"Id":"` + idA + `","Name":"acme-odoo-1"}`, `{"Id":"` + idA + `","Name":"/x/acme-odoo-1"}`, `{"Id":"` + idA + `"}`,
		`{"Id":"../../x","Name":"/acme-odoo-1"}`, `{"Id":"` + idA[:12] + `","Name":"/acme-odoo-1"}`, `not json`, `{}`} {
		odd := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) { w.Write([]byte(body)) })
		one := []string{"acme-odoo-1"}
		if r := ask(server(odd.socket, one, one), TypeDockerLogs, "acme-odoo-1"); r.OK || len(odd.requests()) != 1 {
			t.Errorf("%s: %+v, Docker saw %q", body, r, odd.requests())
		}
	}
}

// Nothing is kept between requests: a recreated container (same name, new ID) works at once, a
// name that moved to another container follows it, and the generation tells the two apart.
func TestTheIDIsLookedUpOnEveryRequest(t *testing.T) {
	names := map[string]string{"acme-odoo-1": idA, "other-odoo-1": idB}
	f := startEngine(t, names, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		w.Write([]byte(r.URL.Path))
	})
	list := []string{"acme-odoo-1"}
	s := server(f.socket, list, list)
	first, again := ask(s, TypeDockerLogs, "acme-odoo-1"), ask(s, TypeDockerLogs, "acme-odoo-1")
	namesMu.Lock()
	names["acme-odoo-1"] = idC
	namesMu.Unlock()
	second := ask(s, TypeDockerLogs, "acme-odoo-1")
	if string(first.Data) != "/containers/"+idA+"/logs" || string(second.Data) != "/containers/"+idC+"/logs" {
		t.Fatalf("%q then %q", first.Data, second.Data)
	}
	if first.Generation == "" || first.Generation != again.Generation || first.Generation == second.Generation || strings.Contains(idA, first.Generation) {
		t.Fatalf("generations %q %q %q", first.Generation, again.Generation, second.Generation)
	}
	if r := ask(s, TypeDockerStop, "acme-odoo-1"); !r.OK || f.requests()[len(f.requests())-1] != "POST /containers/"+idC+"/stop?t=10" {
		t.Fatalf("%+v %q", r, f.requests())
	}
	namesMu.Lock()
	delete(names, "acme-odoo-1")
	namesMu.Unlock()
	for _, typ := range []string{TypeDockerLogs, TypeDockerStart} {
		if r := ask(s, typ, "acme-odoo-1"); r.Error != CodeNotFound {
			t.Errorf("removed container, %s: %+v", typ, r)
		}
	}
}

func TestContainerListsInTheConfiguration(t *testing.T) {
	c, err := ParseConfig("allow_log_containers = [\"acme-db-1\", \"Odoo_17.web\"]\nallow_containers = [\"acme-odoo-1\"]")
	if err != nil || len(c.AllowLogContainers) != 2 || len(c.AllowContainers) != 1 {
		t.Fatalf("%+v %v", c, err)
	}
	if d, _ := ParseConfig(""); len(d.AllowLogContainers) != 0 || len(d.AllowContainers) != 0 {
		t.Fatalf("the default is no container: %+v", d)
	}
	for _, key := range []string{"allow_log_containers", "allow_containers"} {
		for _, bad := range []string{"", "a", "-x1", ".x1", "/acme-odoo-1", "a/b", "acme*", "a b", "a%2f", "a?b", "a#b", "é1", strings.Repeat("a", 129)} {
			if _, err := ParseConfig(key + ` = ["` + bad + `"]`); err == nil {
				t.Errorf("%s: %q should not parse", key, bad)
			}
		}
		// Docker allows a name that looks like an ID, so it parses; it never matches by ID.
		if _, err := ParseConfig(key + ` = ["` + idA + `"]`); err != nil {
			t.Errorf("%s: %v", key, err)
		}
	}
}

// When Docker takes longer than the helper's own limit, the caller must still get the answer
// (unavailable), not a closed connection: the recipe then waits for the real state.
func TestACallThatOutlastsTheHelperIsAnsweredNotDropped(t *testing.T) {
	stall := make(chan struct{})
	defer close(stall)
	f := startEngine(t, map[string]string{"acme-odoo-1": idA}, func(w http.ResponseWriter, r *http.Request) { <-stall })
	s := NewServer(Config{DockerSocket: f.socket, AllowContainers: []string{"acme-odoo-1"}}, "t", 1, slog.New(slog.NewTextHandler(io.Discard, nil)))
	s.Peer = func(net.Conn) (Cred, error) { return Cred{UID: 1}, nil }
	s.WorkTimeout = 300 * time.Millisecond
	sock := filepath.Join(t.TempDir(), "h.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go s.Serve(ctx, ln)
	_, err = Client{Socket: sock, Timeout: 5 * time.Second}.ContainerAction(ctx, "stop", "acme-odoo-1")
	var he *Error
	if !errors.As(err, &he) || he.Code != CodeUnavailable {
		t.Fatalf("got %v", err)
	}
}
