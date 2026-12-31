// Package transfer is the job on a client's server that talks to a backup destination. It sends a finished backup (send.go),
// or tests a destination: it writes a small file, reads it back, compares it and removes it, and asks whether restic
// reaches the same storage. A test makes no store and needs no password of one.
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
	"os"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
	"github.com/shiso-dev/shiso/agent/internal/parts"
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
	Environment int64    // the unit's own, from the side that only root writes
	Backups     []string // the folders of this environment's backups, from the same side
	Requests    string   // the request folder, which only the agent writes to
	Restic      string
	held        *os.File // Restic, opened by Run
	Invocation  string   // the run's, from systemd: a request to cancel names it
	Base        string   // what a folder of the list is walked from: "/"
	Owner       uint32   // who alone may write the parents of such a folder: root
	List        List
	Secrets     func(names ...string) (map[string]string, error)
	Lookup      func(ctx context.Context, host string) ([]netip.Addr, error)
	Dial        func(ctx context.Context, address string) (net.Conn, error)
	Roots       *x509.CertPool // nil: the server's own
	Out         io.Writer
	opened      func()                       // for a test: between the check of a folder and its use
	free        func(dir int) (int64, error) // nil: what the disk says; a test says another
	most        int64                        // how much may come down through the forwarder; 0: little, as a test needs
}

// New is the job as it runs on a server.
func New(environment int64, requests string, list List, secrets func(names ...string) (map[string]string, error), out io.Writer) Job {
	return Job{
		Environment: environment, Requests: requests, List: list, Secrets: secrets, Out: out, Base: "/", Restic: parts.Restic,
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
	q, err := readRequest(j.Requests)
	if err != nil {
		j.say(Line{Event: "failed", Error: badRequest})
		return
	}
	j.say(Line{Event: "started", ID: q.ID})
	limit := longest
	if q.Send != nil {
		limit = longestSend
	}
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	// Opened once: one run uses one version of restic. A server without it still tests a folder.
	held, err := os.OpenFile(j.Restic, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		j.say(Line{Event: "failed", Error: resticMissing})
		return
	}
	if err == nil {
		defer held.Close()
		j.held = held
	}
	if q.Send != nil {
		var stop func()
		ctx, stop = backup.WatchCancel(ctx, j.Requests, j.Invocation, time.Second)
		defer stop()
	}
	var until, snapshot string
	if q.Environment != j.Environment {
		err = &failure{word: otherEnvironment}
	} else if q.Send != nil {
		snapshot, err = j.send(ctx, q)
	} else if q.Kind == localKind {
		err = j.testFolder(q)
	} else {
		until, err = j.testS3(ctx)
	}
	var f *failure
	switch {
	case err == nil && snapshot != "":
		j.say(Line{Event: "stored", Snapshot: snapshot})
		return
	case err == nil:
		j.say(Line{Event: "tested", Until: until})
		return
	case backup.Cancelled(ctx):
		f = &failure{word: cancelled}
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
	c, err := j.storageOf(ctx, values)
	if err != nil {
		return "", err
	}
	until, err := c.tryOut(ctx)
	if err != nil {
		return "", err
	}
	return until, j.restic(ctx, c)
}

// storageOf is the client of the S3 storage that the job's values name.
func (j Job) storageOf(ctx context.Context, values map[string]string) (*client, error) {
	var p place
	if json.Unmarshal([]byte(values[placeName]), &p) != nil {
		return nil, &failure{word: badRequest}
	}
	return j.client(ctx, p, values[keyIDName], values[secretName])
}

// name is a new name in the storage, of nothing that is there.
func name() string {
	b := make([]byte, 8)
	rand.Read(b) // never fails
	return "shiso-test-" + hex.EncodeToString(b)
}
