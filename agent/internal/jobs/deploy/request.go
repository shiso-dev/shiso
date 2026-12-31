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
	runOrder    = "run"
)

var (
	ErrBadRequest = &release.Refusal{Code: "bad_request", Msg: "the request is not one this job takes"}
	requestID     = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

// Request is what the agent asks for. It names nothing on the server: a word, and for facts where a page begins.
type Request struct {
	ID      string `json:"id"`              // the answer repeats it, so nobody takes it for another one's
	Order   *Order `json:"order,omitempty"` // of a run
	Request string `json:"request"`
	From    string `json:"from,omitempty"` // of a question in pages
	Version int    `json:"version"`
}

// Order is the signed text as SHISO wrote it.
type Order struct {
	Statement string `json:"statement"`
	Signature string `json:"signature"`
}

// NewRun is the text of a request to run a signed order.
func NewRun(id string, o Order) string {
	b, _ := json.Marshal(Request{ID: id, Order: &o, Request: runOrder, Version: 1})
	return string(b)
}

// NewCheck is the text of a request for a check.
func NewCheck(id string) string {
	b, _ := json.Marshal(Request{ID: id, Request: check, Version: 1})
	return string(b)
}

// whileReading lets the tests change the file.
var whileReading = func() {}

// TakeFile reads the request and deletes it, whatever it is, before anybody judges it: nothing waits there for the next
// start. The folder belongs to the agent, so its name can be a link, a pipe or a folder, and can change at any moment.
// found is false when there is none.
func TakeFile(folder *os.Root) (raw []byte, found bool, err error) {
	raw, err = ReadRequest(folder)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, false, nil
	}
	if gone := folder.RemoveAll(RequestFile); gone != nil {
		return nil, true, errors.Join(ErrBadRequest, gone)
	}
	if err != nil {
		return nil, true, errors.Join(ErrBadRequest, err)
	}
	return raw, true, nil
}

// Take reads the request for a check. A request with an error can still have the ID that its answer has to carry.
func Take(folder *os.Root) (r Request, found bool, err error) {
	return take(folder, func(r Request) string { return NewCheck(r.ID) })
}

// TakeDeploy reads what the deploy job can be asked: a check, or the run of an order.
func TakeDeploy(folder *os.Root) (Request, bool, error) {
	return take(folder, func(r Request) string {
		if r.Order != nil {
			return NewRun(r.ID, *r.Order)
		}
		return NewCheck(r.ID)
	})
}

// take reads a request that is written letter for letter as form writes it.
func take(folder *os.Root, form func(Request) string) (r Request, found bool, err error) {
	raw, found, err := TakeFile(folder)
	if err != nil || !found {
		return r, found, err
	}
	known := json.Unmarshal(raw, &r) == nil
	if !requestID.MatchString(r.ID) {
		return Request{}, true, ErrBadRequest
	}
	if !known || !bytes.Equal([]byte(form(r)), raw) { // letter for letter: nothing else is a request
		return r, true, ErrBadRequest
	}
	return r, true, nil
}

var errNotPlain = errors.New("not a small file of its own")

// ReadRequest reads it and leaves it there: a small plain file of the folder's owner.
func ReadRequest(folder *os.Root) ([]byte, error) {
	f, info, raw, err := readWhole(folder, RequestFile, maxRequest)
	if err != nil {
		return nil, err
	}
	f.Close()
	owner, err := folder.Stat(".")
	if err != nil {
		return nil, err
	}
	if info.Sys().(*syscall.Stat_t).Uid != owner.Sys().(*syscall.Stat_t).Uid {
		return nil, errNotPlain
	}
	return raw, nil
}

// readWhole reads a small file in a folder where somebody else can put anything in its place at any moment: only a plain
// file with one name is read, and only when nobody writes to it meanwhile. The file stays open for the caller.
func readWhole(folder *os.Root, name string, most int64) (f *os.File, info os.FileInfo, raw []byte, err error) {
	seen, err := folder.Lstat(name)
	if err != nil {
		return nil, nil, nil, err
	}
	if !seen.Mode().IsRegular() {
		return nil, nil, nil, errNotPlain
	}
	f, err = folder.OpenFile(name, os.O_RDONLY|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, nil, nil, errors.Join(errNotPlain, errors.New(err.Error())) // gone meanwhile is no "none"
	}
	if info, err = f.Stat(); err == nil && os.SameFile(seen, info) && info.Mode().IsRegular() && info.Sys().(*syscall.Stat_t).Nlink == 1 && info.Size() <= most {
		if raw, err = io.ReadAll(io.LimitReader(f, most+1)); err == nil {
			whileReading()
			after, err := f.Stat()
			if err == nil && after.Size() == int64(len(raw)) && sameAs(info, after) {
				return f, info, raw, nil
			}
		}
	}
	return nil, nil, nil, errors.Join(errNotPlain, err, f.Close())
}
