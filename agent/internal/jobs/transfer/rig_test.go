package transfer

import (
	"bytes"
	"context"
	"crypto/md5"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

const (
	keyID     = "PLANTEDKEYID0001"
	secretKey = "planted+secret/0123456789abcdef"
	requestID = "0123456789abcdef0123456789abcdef"
	public    = "93.184.215.14"
)

// storage is a small S3: one bucket, objects with versions, and the ways a hostile one behaves.
type storage struct {
	sync.Mutex
	versioned, locked, forgets bool
	answer                     func(w http.ResponseWriter, r *http.Request) bool // true: it has answered
	objects                    map[string][]byte                                 // path?version
	asked                      []string
}

func (s *storage) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	s.Lock()
	defer s.Unlock()
	s.asked = append(s.asked, r.Method+" "+r.RequestURI)
	if s.answer != nil && s.answer(w, r) {
		return
	}
	if !strings.HasPrefix(r.Header.Get("Authorization"), "AWS4-HMAC-SHA256 Credential="+keyID+"/") {
		w.WriteHeader(403)
		return
	}
	version := r.URL.Query().Get("versionId")
	at := r.URL.Path
	switch r.Method {
	case "PUT":
		body, _ := io.ReadAll(r.Body)
		sum := md5.Sum(body)
		if r.Header.Get("Content-Md5") != base64.StdEncoding.EncodeToString(sum[:]) {
			w.WriteHeader(400)
			return
		}
		s.objects[at] = body
		if s.versioned {
			w.Header().Set("x-amz-version-id", "v1")
		}
	case "GET", "HEAD":
		if r.Method == "HEAD" && at == "/backups/" { // the bucket is there
			return
		}
		body, ok := s.objects[at]
		if !ok {
			w.WriteHeader(404)
			return
		}
		if s.versioned {
			w.Header().Set("x-amz-version-id", "v1")
		}
		if s.locked {
			w.Header().Set("x-amz-object-lock-retain-until-date", "2027-05-04T12:00:00Z")
		}
		if r.Method == "GET" {
			w.Write(body)
		}
	case "DELETE":
		switch {
		case s.locked && version != "":
			w.WriteHeader(403)
			fmt.Fprint(w, "<Error><Code>AccessDenied</Code></Error>")
			return
		case !s.forgets:
			delete(s.objects, at)
		}
		w.WriteHeader(204)
	}
}

type fixedList map[int64][]string

func (l fixedList) Folders(environment int64) ([]string, error) { return l[environment], nil }

type rig struct {
	t       *testing.T
	store   *storage
	server  *httptest.Server
	job     Job
	out     *bytes.Buffer
	dialed  []string
	restic  string // where the fake restic writes what it was given
	place   map[string]any
	lookups int
}

// newRig is a job whose storage and restic are made up. The request asks for S3 of environment 7.
func newRig(t *testing.T) *rig {
	r := &rig{t: t, store: &storage{objects: map[string][]byte{}}, out: &bytes.Buffer{}}
	r.server = httptest.NewTLSServer(r.store)
	t.Cleanup(r.server.Close)
	roots := x509.NewCertPool()
	roots.AddCert(r.server.Certificate())
	r.place = map[string]any{"endpoint": "https://example.com", "region": "", "bucket": "backups", "folder": "odoo", "allow_private": false}
	bin := t.TempDir()
	r.restic = filepath.Join(bin, "seen")
	r.setRestic(10)
	r.job = Job{
		Environment: 7, Requests: t.TempDir(), List: fixedList{}, Restic: filepath.Join(bin, "restic"), Base: "/", Owner: 0, Roots: roots, Out: r.out,
		Secrets: func(names ...string) (map[string]string, error) {
			place, _ := json.Marshal(r.place)
			return map[string]string{"STORAGE_KEY_ID": keyID, "STORAGE_SECRET": secretKey, "STORAGE_PLACE": string(place)}, nil
		},
		Lookup: func(context.Context, string) ([]netip.Addr, error) {
			r.lookups++
			return []netip.Addr{netip.MustParseAddr(public)}, nil
		},
		Dial: func(ctx context.Context, address string) (net.Conn, error) {
			r.dialed = append(r.dialed, address)
			return (&net.Dialer{}).DialContext(ctx, "tcp", r.server.Listener.Addr().String())
		},
	}
	r.request(Request{ID: requestID, Environment: 7, Kind: "s3"})
	return r
}

func (r *rig) setRestic(code int) {
	script := fmt.Sprintf("#!/bin/sh\n{ echo \"$@\"; echo ---; env; } > %s\necho \"$AWS_SECRET_ACCESS_KEY $AWS_ACCESS_KEY_ID\" >&2\nexit %d\n", r.restic, code)
	if err := os.WriteFile(filepath.Join(filepath.Dir(r.restic), "restic"), []byte(script), 0o755); err != nil {
		r.t.Fatal(err)
	}
}

func (r *rig) request(q Request) {
	if err := os.WriteFile(filepath.Join(r.job.Requests, RequestFile), []byte(q.Text()), 0o644); err != nil {
		r.t.Fatal(err)
	}
}

// run returns the last line, and fails when anything the job wrote holds the login.
func (r *rig) run() Line {
	r.out.Reset()
	r.job.Run(context.Background())
	for _, planted := range []string{keyID, secretKey} {
		if strings.Contains(r.out.String(), planted) {
			r.t.Fatalf("the login is in the output:\n%s", r.out)
		}
	}
	lines := strings.Split(strings.TrimSpace(r.out.String()), "\n")
	last, ok := ParseLine(lines[len(lines)-1])
	if !ok {
		r.t.Fatalf("not a line of the job: %q", r.out)
	}
	return last
}

func (r *rig) wants(event, word, code string) {
	r.t.Helper()
	if l := r.run(); l.Event != event || l.Error != word || l.Code != code {
		r.t.Fatalf("got %+v, want %s %q %q", l, event, word, code)
	}
}
