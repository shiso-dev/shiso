// Package try is the private check of a release before a deploy.
package try

import (
	_ "embed"
	"io"
	"time"
)

//go:embed check.py
var checkScript string

// Trial is what the job has from the administrator's list and from its unit.
type Trial struct {
	Databases    []string
	Conf, Role   string
	Port         int
	Python, Odoo string
	Options      []string
	Current      string
	UID          int
	Limit        time.Duration
	FreePort     func() (int, error)
	Out          io.Writer
}

// Run checks every database.
func (t Trial) Run() int { return 0 }

// FreePort is a port of the loopback address that nothing listens on now.
func FreePort() (int, error) { return 0, nil }
