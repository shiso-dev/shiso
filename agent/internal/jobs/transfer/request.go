package transfer

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path"
	"regexp"
	"strconv"
	"syscall"

	"golang.org/x/sys/unix"
)

const (
	// RequestFile is the one name in the request folder, beside the socket of the secrets, that the job looks at.
	RequestFile = "request.json"
	maxRequest  = 4 << 10
)

var unitRe = regexp.MustCompile(`^shiso-job-transfer-e([1-9][0-9]{0,17})\.service$`)

// Unit is the transfer job of an environment on its server, and User the one that only this job has.
func Unit(environment int64) string {
	return "shiso-job-transfer-e" + strconv.FormatInt(environment, 10) + ".service"
}

func User(environment int64) string {
	return "shiso-transfer-" + strconv.FormatInt(environment, 10)
}

// EnvironmentOf says whose transfer job a unit is; false for any other name.
func EnvironmentOf(unit string) (int64, bool) {
	m := unitRe.FindStringSubmatch(unit)
	if m == nil {
		return 0, false
	}
	n, err := strconv.ParseInt(m[1], 10, 64)
	return n, err == nil
}

// Request is what the agent asks for.
type Request struct {
	ID          string `json:"id"` // the answer repeats it
	Environment int64  `json:"environment"`
	Kind        string `json:"kind"`             // "s3" or "local"
	Folder      string `json:"folder,omitempty"` // of this server, for "local"
	Send        *Send  `json:"send,omitempty"`   // nil: a test of the destination
}

// SecretNames are the values the job of this request takes, sorted: the storage's login and place when it is S3, and
// the store's password when something is sent.
func (r Request) SecretNames() (names []string) {
	if r.Kind == s3Kind {
		names = []string{keyIDName, placeName, secretName}
	}
	if r.Send != nil {
		names = append([]string{passwordName}, names...)
	}
	return names
}

// Text is the one way to write a request.
func (r Request) Text() string {
	b, _ := json.Marshal(r) // strings and numbers always marshal
	return string(b)
}

// Valid says whether every value has its form. It does not say that this server allows any of it.
func (r Request) Valid() bool {
	folder := r.Kind == localKind && path.IsAbs(r.Folder) && path.Clean(r.Folder) == r.Folder && r.Folder != "/"
	return idRe.MatchString(r.ID) && r.Environment > 0 && (folder || r.Kind == s3Kind && r.Folder == "") &&
		(r.Send == nil || r.Send.valid(r.Environment))
}

// readRequest reads a small file of the agent's, without following a link or waiting for a pipe.
func readRequest(folder string) (r Request, err error) {
	notPlain := errors.New("not a small file of the agent's")
	dir, err := os.OpenRoot(folder)
	if err != nil {
		return r, err
	}
	defer dir.Close()
	seen, err := dir.Lstat(RequestFile)
	if err != nil || !seen.Mode().IsRegular() { // opening a pipe or a device can already do something
		return r, notPlain
	}
	f, err := dir.OpenFile(RequestFile, os.O_RDONLY|unix.O_NONBLOCK|unix.O_NOFOLLOW, 0)
	if err != nil {
		return r, err
	}
	defer f.Close()
	info, err := f.Stat()
	owner, err2 := dir.Stat(".")
	if err := errors.Join(err, err2); err != nil {
		return r, err
	}
	if !os.SameFile(seen, info) || info.Sys().(*syscall.Stat_t).Uid != owner.Sys().(*syscall.Stat_t).Uid {
		return r, notPlain
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxRequest+1))
	if err != nil || len(raw) > maxRequest || json.Unmarshal(raw, &r) != nil || !bytes.Equal([]byte(r.Text()), raw) || !r.Valid() { // letter for letter
		return Request{}, notPlain
	}
	return r, nil
}
