package helper

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const agentUID = 4242

// serve starts a Server on a real unix socket. fakeUID is what the faked peer check reports.
func serve(t *testing.T, tr *tree, fakeUID uint32, tweak func(*Server)) (socket string, srv *Server) {
	t.Helper()
	srv = NewServer(Config{AllowPaths: tr.reader.patterns, DockerSocket: filepath.Join(t.TempDir(), "none.sock")},
		"9.9.9-test", agentUID, slog.New(slog.NewTextHandler(io.Discard, nil)))
	srv.Peer = func(net.Conn) (Cred, error) { return Cred{UID: fakeUID, PID: 1}, nil }
	if tweak != nil {
		tweak(srv)
	}
	socket = filepath.Join(t.TempDir(), "h.sock")
	ln, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { srv.Serve(ctx, ln); close(done) }()
	t.Cleanup(func() { cancel(); <-done })
	return socket, srv
}

// raw sends bytes as they are and returns the decoded reply.
func raw(t *testing.T, socket string, payload []byte) Response {
	t.Helper()
	conn, err := net.Dial("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	conn.Write(payload) // the server may answer and close before reading it all
	conn.(*net.UnixConn).CloseWrite()
	var r Response
	if err := json.NewDecoder(conn).Decode(&r); err != nil {
		t.Fatalf("no reply: %v", err)
	}
	return r
}

func TestAnotherUIDIsRefusedBeforeTheRequestIsRead(t *testing.T) {
	tr := newTree(t)
	sock, _ := serve(t, tr, agentUID+1, nil)
	conn, err := net.Dial("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	// Send nothing at all: a refusal that waited for the request would hang until the deadline.
	var r Response
	if err := json.NewDecoder(conn).Decode(&r); err != nil || r.OK || r.Error != CodeForbiddenPeer {
		t.Fatalf("reply %+v, %v", r, err)
	}
	// And a perfectly good request from that uid gets no file.
	r = raw(t, sock, []byte(`{"type":"file.read","path":"`+tr.p("etc/odoo/odoo.conf")+`"}`))
	if r.OK || len(r.Data) != 0 || r.Error != CodeForbiddenPeer {
		t.Fatalf("reply %+v", r)
	}
}

func TestAPeerThatCannotBeIdentifiedIsRefused(t *testing.T) {
	sock, _ := serve(t, newTree(t), agentUID, func(s *Server) {
		s.Peer = func(net.Conn) (Cred, error) { return Cred{UID: agentUID}, os.ErrInvalid }
	})
	if r := raw(t, sock, []byte(`{"type":"helper.status"}`)); r.OK || r.Error != CodeForbiddenPeer {
		t.Fatalf("%+v", r)
	}
}

func TestTheRealSocketCredentialCheck(t *testing.T) {
	tr := newTree(t)
	me := uint32(os.Getuid())
	sock, _ := serve(t, tr, 0, func(s *Server) { s.Peer = PeerCred; s.AgentUID = me })
	if v, err := (Client{Socket: sock}).Status(context.Background()); err != nil || v != "9.9.9-test" {
		t.Fatalf("own uid: %q %v", v, err)
	}
	sock, _ = serve(t, tr, 0, func(s *Server) { s.Peer = PeerCred; s.AgentUID = me + 1 })
	_, err := Client{Socket: sock}.Status(context.Background())
	if he, ok := err.(*Error); !ok || he.Code != CodeForbiddenPeer {
		t.Fatalf("another uid: %v", err)
	}
}

func TestRequestsAreBoundedAndStrict(t *testing.T) {
	tr := newTree(t)
	sock, _ := serve(t, tr, agentUID, nil)
	big := `{"type":"file.read","path":"` + strings.Repeat("a", MaxRequestBytes) + `"}`
	cases := []struct{ what, payload, code string }{
		{"oversized", big, CodeBadRequest},
		{"not JSON", `GET / HTTP/1.1`, CodeBadRequest},
		{"empty", ``, CodeBadRequest},
		{"unknown field", `{"type":"helper.status","shell":"id"}`, CodeBadRequest},
		{"wrong field type", `{"type":5}`, CodeBadRequest},
		{"array", `[{"type":"helper.status"}]`, CodeBadRequest},
		{"unknown type", `{"type":"file.write","path":"/etc/odoo/x.conf"}`, CodeRefused},
		{"mutating docker type", `{"type":"docker.post","path":"/containers/create"}`, CodeRefused},
		{"exec type", `{"type":"exec","unit":"ssh.service"}`, CodeRefused},
		{"no type", `{}`, CodeRefused},
		{"docker POST", `{"type":"docker.get","path":"/version","method":"POST"}`, CodeRefused},
		{"docker path", `{"type":"docker.get","path":"/containers/create"}`, CodeRefused},
		{"file outside", `{"type":"file.read","path":"/etc/shadow"}`, CodeRefused},
		{"unit injection", `{"type":"systemd.show","unit":"a.service;id","properties":["Id"]}`, CodeRefused},
	}
	for _, c := range cases {
		if r := raw(t, sock, []byte(c.payload)); r.OK || r.Error != c.code {
			t.Errorf("%s: %+v", c.what, r)
		}
	}
	r := raw(t, sock, []byte(`{"type":"file.read","path":"`+tr.p("etc/odoo/odoo.conf")+`"}`))
	if !r.OK || string(r.Data) != "admin_passwd = fake\n" {
		t.Fatalf("a good request after the bad ones: %+v", r)
	}
}

func TestASilentClientIsCutOff(t *testing.T) {
	sock, _ := serve(t, newTree(t), agentUID, func(s *Server) { s.ReadTimeout = 150 * time.Millisecond })
	conn, err := net.Dial("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	start := time.Now()
	var r Response
	if err := json.NewDecoder(conn).Decode(&r); err != nil || r.Error != CodeBadRequest {
		t.Fatalf("reply %+v, %v", r, err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatalf("took %v", time.Since(start))
	}
}

func TestOnlyMaxConnsRunAtOnce(t *testing.T) {
	sock, _ := serve(t, newTree(t), agentUID, func(s *Server) { s.MaxConns = 2; s.ReadTimeout = 3 * time.Second })
	var held []net.Conn
	for range 2 { // two silent clients occupy both slots
		c, err := net.Dial("unix", sock)
		if err != nil {
			t.Fatal(err)
		}
		held = append(held, c)
		defer c.Close()
	}
	time.Sleep(100 * time.Millisecond)
	if r := raw(t, sock, []byte(`{"type":"helper.status"}`)); r.Error != CodeBusy {
		t.Fatalf("third connection: %+v", r)
	}
	held[0].Close()
	time.Sleep(200 * time.Millisecond)
	if r := raw(t, sock, []byte(`{"type":"helper.status"}`)); !r.OK {
		t.Fatalf("after a slot was freed: %+v", r)
	}
}

func TestClientRoundTrip(t *testing.T) {
	tr := newTree(t)
	sock, _ := serve(t, tr, agentUID, nil)
	c := Client{Socket: sock}
	ctx := context.Background()
	data, err := c.ReadFile(ctx, tr.p("etc/odoo/odoo.conf"))
	if err != nil || string(data) != "admin_passwd = fake\n" {
		t.Fatalf("ReadFile: %q %v", data, err)
	}
	_, err = c.ReadFile(ctx, tr.p("secret/shadow.conf"))
	if he, ok := err.(*Error); !ok || he.Code != CodeRefused {
		t.Fatalf("outside: %v", err)
	}
	if _, _, err = c.DockerGet(ctx, "/containers/create"); err == nil {
		t.Fatal("DockerGet accepted a mutating path")
	}
	if _, err = c.SystemdShow(ctx, "ssh.service", "ExecStart"); err == nil {
		t.Fatal("SystemdShow accepted ExecStart")
	}
	if _, err = (Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}).Status(ctx); err == nil ||
		!strings.Contains(err.Error(), "not reachable") {
		t.Fatalf("no helper: %v", err)
	}
}

func TestListenCreatesTheSocketWithTheRightModeAndRefusesOtherFiles(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("chown to root needs root; covered by scripts/acceptance/a6_helper.sh")
	}
	p := filepath.Join(t.TempDir(), "h.sock")
	ln, err := Listen(p, os.Getgid())
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	fi, err := os.Lstat(p)
	if err != nil || fi.Mode()&os.ModeSocket == 0 || fi.Mode().Perm() != 0o660 {
		t.Fatalf("socket %v, %v", fi, err)
	}
	os.WriteFile(p+".x", nil, 0o600)
	if _, err := Listen(p+".x", 0); err == nil {
		t.Fatal("listened over a regular file")
	}
}

// Review R1: work that uses its whole time still gets its answer to the client. The reply has
// its own time after the work, so the caller reads `unavailable`, not a broken connection.
func TestWorkThatRunsOutOfTimeIsStillAnswered(t *testing.T) {
	slow := fakeSystemctl(t, "exec sleep 5")
	docker := startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) { <-r.Context().Done() })
	const name = "acme-odoo-1"
	sock, _ := serve(t, newTree(t), agentUID, func(s *Server) {
		s.WorkTimeout = 200 * time.Millisecond
		s.systemctl, s.dockerSock = slow, docker.socket
		s.service = serviceCtl{allowUnits: []string{"odoo.service"}, allowContainers: []string{name}, systemctl: slow, dockerSock: docker.socket}
	})
	client := Client{Socket: sock}
	for kind, call := range map[string]func() error{
		"unit": func() error { return client.ServiceAction(context.Background(), "restart", "odoo.service") },
		"container": func() error {
			_, err := client.ContainerAction(context.Background(), "restart", name)
			return err
		},
	} {
		var he *Error
		if err := call(); !errors.As(err, &he) || he.Code != CodeUnavailable {
			t.Errorf("%s: want a helper error `unavailable`, got %v", kind, err)
		}
	}
}
