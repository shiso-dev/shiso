package helper

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
)

// ClosedDir holds an empty file for each Odoo that must not start now, because a job of SHISO's is changing it
// or has to repair it first. Only root writes there.
const ClosedDir = "/var/lib/shiso-closed"

// ClosedMark is that file for a thing, written as in a signed order: systemd:<unit> or docker:<container>.
func ClosedMark(thing string) string { return ClosedDir + "/" + thing }

// refuseClosed: a closed Odoo is not started or restarted. Only a mark that is certainly not there counts as open.
func (c serviceCtl) refuseClosed(verb, thing string) *Response {
	if verb == "stop" {
		return nil
	}
	if _, err := os.Lstat(filepath.Join(c.closed, thing)); errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	r := fail(CodeRefused, "closed: a job of SHISO's is changing this Odoo, or has to repair it first")
	return &r
}

// ServiceRefused: a unit that service control never touches, such as the system's own and SHISO's.
func ServiceRefused(unit string) bool { return verbRefused("restart", unit) }
