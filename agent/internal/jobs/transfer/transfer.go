// Package transfer is the job on a client's server that talks to a backup destination. Here: the test of one. It writes a
// small file, reads it back, compares it and removes it, and asks whether restic reaches the same storage. It makes no
// store and needs no password of one.
//
// The login of an S3 storage comes from the agent's memory over a socket (package secrets). It is in no argument, file or
// output, and restic gets it in its environment only. Nothing a storage says leaves the server: an answer is fixed words.
package transfer

import (
	"context"
	"crypto/rand"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/netip"
	"time"
)

const (
	s3Kind    = "s3"
	localKind = "local"
	longest   = 2 * time.Minute
	// The names of the values a test of S3 storage is given: the login, and where the storage is.
	keyIDName, secretName, placeName = "STORAGE_KEY_ID", "STORAGE_SECRET", "STORAGE_PLACE"
)

// List is what this server's administrator allows: the folders that backups of an environment may be copied to.
type List interface {
	Folders(environment int64) ([]string, error)
}

// Job is one run of the transfer job. New fills in what a server has.
type Job struct {
	Environment int64  // the unit's own, from the side that only root writes
	Requests    string // the request folder, which only the agent writes to
	Restic      string
	Base        string // what a folder of the list is walked from: "/"
	Owner       uint32 // who alone may write the parents of such a folder: root
	List        List
	Secrets     func(names ...string) (map[string]string, error)
	Lookup      func(ctx context.Context, host string) ([]netip.Addr, error)
	Dial        func(ctx context.Context, address string) (net.Conn, error)
	Roots       *x509.CertPool // nil: the server's own
	Out         io.Writer
	opened      func() // for a test: between the check of a folder and its use
}

// New is the job as it runs on a server.
func New(environment int64, requests string, list List, secrets func(names ...string) (map[string]string, error), out io.Writer) Job {
	return Job{
		Environment: environment, Requests: requests, List: list, Secrets: secrets, Out: out, Base: "/", Restic: "/usr/local/lib/shiso-agent/restic",
		Lookup: func(ctx context.Context, host string) ([]netip.Addr, error) {
			return net.DefaultResolver.LookupNetIP(ctx, "ip", host)
		},
		Dial: func(ctx context.Context, address string) (net.Conn, error) {
			return (&net.Dialer{Timeout: 10 * time.Second}).DialContext(ctx, "tcp", address)
		},
	}
}

// Run does what the request asks and writes what became of it, as lines.
func (j Job) Run(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, longest)
	defer cancel()
	q, err := readRequest(j.Requests)
	if err != nil {
		j.say(Line{Event: "failed", Error: badRequest})
		return
	}
	j.say(Line{Event: "started", ID: q.ID})
	var until string
	if q.Environment != j.Environment {
		err = &failure{word: otherEnvironment}
	} else if q.Kind == localKind {
		err = j.testFolder(q)
	} else {
		until, err = j.testS3(ctx)
	}
	var f *failure
	switch {
	case err == nil:
		j.say(Line{Event: "tested", Until: until})
		return
	case ctx.Err() != nil:
		f = &failure{word: stopped}
	case !errors.As(err, &f):
		f = &failure{word: failed} // its text may say anything, so none of it is written
	}
	j.say(Line{Event: "failed", Error: f.word, Code: f.code})
}

func (j Job) say(l Line) {
	l.V = 1
	io.WriteString(j.Out, l.text()+"\n")
}

// place is where an S3 storage is, as SHISO has the record.
type place struct {
	Endpoint     string `json:"endpoint"`
	Region       string `json:"region"`
	Bucket       string `json:"bucket"`
	Folder       string `json:"folder"`
	AllowPrivate bool   `json:"allow_private"`
}

func (j Job) testS3(ctx context.Context) (string, error) {
	values, err := j.Secrets(keyIDName, secretName, placeName)
	if err != nil {
		return "", &failure{word: noSecrets}
	}
	var p place
	if json.Unmarshal([]byte(values[placeName]), &p) != nil {
		return "", &failure{word: badRequest}
	}
	c, err := j.client(ctx, p, values[keyIDName], values[secretName])
	if err != nil {
		return "", err
	}
	until, err := c.tryOut(ctx)
	if err != nil {
		return "", err
	}
	return until, j.restic(ctx, c)
}

// name is a new name in the storage, of nothing that is there.
func name() string {
	b := make([]byte, 8)
	rand.Read(b) // never fails
	return "shiso-test-" + hex.EncodeToString(b)
}
