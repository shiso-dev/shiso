package deploy

// The body of `job run try-copy`. It runs as Odoo's user and beside the client's code, so what it says is that
// user's word. It does only what a whole order of root's names.

import (
	"context"
	_ "embed"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
	"unicode"
)

//go:embed dbcopy.py
var copyScript string

// RunCopy does what the order in the folder of credentials says, and answers "done" or one word with the place of
// the database in the order.
func (f Facts) RunCopy(credentials string) int {
	out := Output{W: f.Out}
	out.Start("")
	if f.Broken != "" {
		out.Fail(f.Broken)
		return 1
	}
	order, err := f.readCopyOrder(credentials)
	if err != nil || os.Geteuid() == 0 {
		out.Fail("bad_request")
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(len(order.Databases)*order.Minutes)*time.Minute+time.Minute)
	defer cancel()
	address := ""
	if len(f.Addresses) > 0 {
		if address = f.answering(ctx); address == "" {
			out.Fail("no_database_server")
			return 1
		}
	}
	in, _ := json.Marshal(map[string]any{"verb": order.Verb, "databases": order.Databases, "minutes": order.Minutes,
		"program": "shiso-copy-e" + strconv.FormatInt(f.Environment, 10), "conf": f.Conf, "odoo": f.Odoo, "options": f.options(),
		"socket": f.Socket, "address": address, "port": f.Port, "role": f.Role})
	said, word := f.python(ctx, copyScript, in)
	var a struct {
		Result   string   `json:"result"`
		Database *int     `json:"database"`
		Said     []string `json:"said"`
	}
	if word == "" && json.Unmarshal(said, &a) != nil {
		word = "bad_answer"
	}
	if word != "" {
		out.Fail(word)
		return 1
	}
	for _, line := range a.Said {
		// The journal is read for lines that begin with "{": nothing of a stranger's may begin one.
		fmt.Fprintln(os.Stderr, "database copy:", strings.Map(func(r rune) rune {
			if unicode.IsPrint(r) {
				return r
			}
			return ' '
		}, line))
	}
	result := Result{"result": {a.Result}}
	if a.Database != nil {
		result["database"] = []string{strconv.Itoa(*a.Database)}
	}
	out.Done(result)
	return 0
}

// readCopyOrder reads the credential that systemd made of update.json.
func (f Facts) readCopyOrder(credentials string) (CopyOrder, error) {
	file, err := os.Open(filepath.Join(credentials, "job"))
	if err != nil {
		return CopyOrder{}, err
	}
	defer file.Close()
	raw, err := io.ReadAll(io.LimitReader(file, maxSaid))
	if err != nil {
		return CopyOrder{}, err
	}
	return parseCopyOrder(raw, f.Environment, f.Databases)
}
