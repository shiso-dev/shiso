package deploy

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"regexp"
	"syscall"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
)

const (
	// RequestFile is the one name in the request folder that the job looks at.
	RequestFile = "request.json"
	maxRequest  = 128 << 10
	check       = "check"
)

var (
	ErrBadRequest = &release.Refusal{Code: "bad_request", Msg: "the request is not one this job takes"}
	requestID     = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

// Request is what the agent asks for. It names nothing on the server, and there is one word for it.
type Request struct {
	ID      string `json:"id"` // the answer repeats it, so nobody takes it for another one's
	Request string `json:"request"`
	Version int    `json:"version"`
}

// NewCheck is the text of a request for a check.
func NewCheck(id string) string {
	b, _ := json.Marshal(Request{ID: id, Request: check, Version: 1})
	return string(b)
}

// whileReading lets the tests change the file.
var whileReading = func() {}

// Take reads the request and deletes it, whatever it is, before anybody judges it: nothing waits there for the next
// start. The folder belongs to the agent, so its name can be a link, a pipe or a folder, and can change at any moment.
// found is false when there is none. A request with an error can still have the ID that its answer has to carry.
func Take(folder *os.Root) (r Request, found bool, err error) {
	raw, err := readRequest(folder)
	if errors.Is(err, fs.ErrNotExist) {
		return r, false, nil
	}
	if gone := folder.RemoveAll(RequestFile); gone != nil {
		return Request{}, true, errors.Join(ErrBadRequest, gone)
	}
	if err != nil {
		return Request{}, true, errors.Join(ErrBadRequest, err)
	}
	known := json.Unmarshal(raw, &r) == nil
	if !requestID.MatchString(r.ID) {
		return Request{}, true, ErrBadRequest
	}
	if !known || !bytes.Equal([]byte(NewCheck(r.ID)), raw) { // letter for letter: nothing else is a request
		return r, true, ErrBadRequest
	}
	return r, true, nil
}

func readRequest(folder *os.Root) ([]byte, error) {
	info, err := folder.Lstat(RequestFile)
	if err != nil {
		return nil, err
	}
	refused := errors.New("not a small file of the agent's own")
	if !info.Mode().IsRegular() {
		return nil, refused
	}
	owner, err := folder.Stat(".")
	if err != nil {
		return nil, err
	}
	f, err := folder.OpenFile(RequestFile, os.O_RDONLY|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, errors.Join(refused, errors.New(err.Error())) // gone meanwhile is no "none"
	}
	defer f.Close()
	before, err := f.Stat()
	if err != nil {
		return nil, err
	}
	st, ok := before.Sys().(*syscall.Stat_t)
	if !ok || !os.SameFile(info, before) || !before.Mode().IsRegular() || st.Nlink != 1 || before.Size() > maxRequest || st.Uid != owner.Sys().(*syscall.Stat_t).Uid {
		return nil, refused
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxRequest+1))
	if err != nil {
		return nil, err
	}
	whileReading()
	after, err := f.Stat()
	if err != nil || after.Size() != int64(len(raw)) || !after.ModTime().Equal(before.ModTime()) || after.Sys().(*syscall.Stat_t).Ctim != st.Ctim {
		return nil, refused
	}
	return raw, nil
}
