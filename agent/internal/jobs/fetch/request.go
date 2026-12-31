package fetch

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"regexp"
	"strconv"
	"syscall"

	"golang.org/x/sys/unix"
)

const (
	// RequestFile is the one name in the request folder, beside the socket of the keys, that the job looks at.
	RequestFile = "request.json"
	maxRequest  = 128 << 10
	mostKeys    = 16 // SHISO gives a job at most so many values (docs/protocol/agent-v1.md, 6.6)
)

var (
	requestID = regexp.MustCompile(`^[0-9a-f]{32}$`)
	commitRe  = regexp.MustCompile(`^[0-9a-f]{40}$`)
	unitRe    = regexp.MustCompile(`^shiso-job-fetch-[a-z0-9][a-z0-9-]{0,39}\.service$`)
)

// IsUnit: the exact name of a fetch job's unit.
func IsUnit(name string) bool { return unitRe.MatchString(name) }

// User is the one that only the fetch job of this environment has.
func User(environment int64) string { return "shiso-fetch-" + strconv.FormatInt(environment, 10) }

// Request is what the agent asks for. A project with more than 16 repositories that need a key takes several runs: the
// one that has the main repository in its list is the last one, and writes the files.
type Request struct {
	ID           string   `json:"id"`          // the answer repeats it
	Environment  int64    `json:"environment"` // whose lease SHISO holds
	Repository   string   `json:"repository"`  // the main one
	Branch       string   `json:"branch"`
	Commit       string   `json:"commit"`
	Repositories []string `json:"repositories"` // to fetch now
	Gigabytes    int64    `json:"gigabytes"`    // of one copy
	Minutes      int64    `json:"minutes"`
}

// Text is the one way to write a request.
func (r Request) Text() string {
	b, _ := json.Marshal(r) // strings, numbers and a list of strings always marshal
	return string(b)
}

// Valid says whether every value has its form. It does not say that this server allows any of it.
func (r Request) Valid() bool {
	seen := map[string]bool{}
	for _, address := range r.Repositories {
		if _, ok := parseAddress(address); !ok || seen[address] {
			return false
		}
		seen[address] = true
	}
	_, ok := parseAddress(r.Repository)
	return ok && requestID.MatchString(r.ID) && r.Environment > 0 && isBranch(r.Branch) && commitRe.MatchString(r.Commit) &&
		len(seen) > 0 && len(KeyNames(r.Repositories)) <= mostKeys && r.Gigabytes > 0 && r.Gigabytes <= 1_000_000 && r.Minutes > 0 && r.Minutes <= 1_000_000
}

// KeyNames are the names of the keys that a run needs, in the order of its repositories: the first one that is read over
// SSH has KEY_1. Over HTTPS there is no key.
func KeyNames(repositories []string) (names []string) {
	for _, address := range repositories {
		if a, ok := parseAddress(address); ok && a.ssh {
			names = append(names, "KEY_"+strconv.Itoa(len(names)+1))
		}
	}
	return names
}

var errNotPlain = errors.New("not a small file of the agent's")

// readRequest leaves the request where it is: the folder is the agent's, and this job can only read there. An old one
// that is started again fetches what is there already.
func readRequest(folder string) (r Request, err error) {
	dir, err := os.OpenRoot(folder)
	if err != nil {
		return r, err
	}
	defer dir.Close()
	seen, err := dir.Lstat(RequestFile)
	if err != nil {
		return r, err
	}
	if !seen.Mode().IsRegular() { // opening a pipe or a device can already do something
		return r, errNotPlain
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
	if !os.SameFile(seen, info) || !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Uid != owner.Sys().(*syscall.Stat_t).Uid {
		return r, errNotPlain
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxRequest+1))
	if err != nil {
		return r, err
	}
	if len(raw) > maxRequest || json.Unmarshal(raw, &r) != nil || !bytes.Equal([]byte(r.Text()), raw) || !r.Valid() { // letter for letter
		return Request{}, errNotPlain
	}
	return r, nil
}
