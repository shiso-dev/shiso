// Package setup is what the agent asks the setup job of a server, and the text that a person reads before the job
// writes anything. The agent, the job and SHISO have to agree on both, letter for letter.
package setup

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"regexp"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// Request is a look, which changes nothing and is signed by nobody, or an order that SHISO signed. Exactly one of the two.
type Request struct {
	ID          string `json:"id"` // the answer repeats it
	Version     int    `json:"version"`
	Environment int64  `json:"environment"` // whose records count; an order names it once more, signed
	Look        *Look  `json:"look,omitempty"`
	Order       *Order `json:"order,omitempty"`
}

// Look is what an order would say, without the number of a text: nobody has read one yet.
type Look struct {
	EnvironmentKind string          `json:"environment_kind"`
	Setup           statement.Setup `json:"setup"`
}

// Order is the signed text as SHISO wrote it.
type Order struct {
	Statement string `json:"statement"`
	Signature string `json:"signature"`
}

// Text is the request as the job takes it.
func (r Request) Text() string {
	r.Version = 1
	b, _ := json.Marshal(r) // strings, numbers and lists of them always marshal
	return string(b)
}

var requestID = regexp.MustCompile(`^[0-9a-f]{32}$`)

// Take reads the request and deletes it, whatever it is. A request with an error can still have the ID that its answer
// has to carry.
func Take(folder *os.Root) (r Request, found bool, err error) {
	raw, found, err := deploy.TakeFile(folder)
	if err != nil || !found {
		return r, found, err
	}
	known := json.Unmarshal(raw, &r) == nil
	if !requestID.MatchString(r.ID) {
		return Request{}, true, deploy.ErrBadRequest
	}
	if !known || !bytes.Equal([]byte(r.Text()), raw) || (r.Look == nil) == (r.Order == nil) {
		return Request{ID: r.ID}, true, deploy.ErrBadRequest
	}
	return r, true, nil
}

// Sum is the number of a text: the SHA-256 of its lines in UTF-8, each with one line break behind it, the last one too.
func Sum(lines []string) string {
	h := sha256.New()
	for _, l := range lines {
		h.Write([]byte(l + "\n"))
	}
	return hex.EncodeToString(h.Sum(nil))
}
