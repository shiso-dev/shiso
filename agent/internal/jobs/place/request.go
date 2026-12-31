package place

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"regexp"
	"strconv"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// RequestFile is the one name in the request folder that the job looks at.
const RequestFile = deploy.RequestFile

var (
	requestID = regexp.MustCompile(`^[0-9a-f]{32}$`)
	commitRe  = regexp.MustCompile(`^[0-9a-f]{40}$`)
	unitRe    = regexp.MustCompile(`^shiso-job-place-e[1-9][0-9]{0,18}\.service$`)
)

// Unit is the one of the place job of an environment.
func Unit(environment int64) string {
	return "shiso-job-place-e" + strconv.FormatInt(environment, 10) + ".service"
}

// IsUnit: the exact name of a place job's unit.
func IsUnit(name string) bool { return unitRe.MatchString(name) }

// Request is what the agent asks for. It is not signed: a release does nothing until a signed order names it, and what
// the job protects it knows by itself.
type Request struct {
	ID            string   `json:"id"`          // the answer repeats it
	Environment   int64    `json:"environment"` // whose lease SHISO holds
	Release       string   `json:"release"`     // the folder's name: the commit, or the commit, "-" and more
	Commit        string   `json:"commit"`
	ContentNumber string   `json:"content_number"` // that the files must have
	Keep          []string `json:"keep"`           // the releases that SHISO holds; every other one may go
}

// Text is the one way to write a request.
func (r Request) Text() string {
	b, _ := json.Marshal(r) // strings, numbers and a list of strings always marshal
	return string(b)
}

// Valid says whether every value has its form.
func (r Request) Valid() bool {
	for _, name := range r.Keep {
		if !statement.ValidName(name) {
			return false
		}
	}
	return r.Keep != nil && requestID.MatchString(r.ID) && r.Environment > 0 && commitRe.MatchString(r.Commit) &&
		statement.ValidName(r.Release) && (r.Release == r.Commit || strings.HasPrefix(r.Release, r.Commit+"-")) &&
		statement.ValidNumber(r.ContentNumber)
}

var errBadRequest = errors.New("not a request of this job")

// readRequest leaves the request where it is: the folder is the agent's, and this job can only read there. An old one
// that is started again places nothing new.
func readRequest(folder *os.Root) (r Request, err error) {
	raw, err := deploy.ReadRequest(folder)
	if err != nil {
		return r, err
	}
	if json.Unmarshal(raw, &r) != nil || !bytes.Equal([]byte(r.Text()), raw) || !r.Valid() { // letter for letter
		return Request{}, errBadRequest
	}
	return r, nil
}
