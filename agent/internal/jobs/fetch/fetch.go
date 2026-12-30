// Package fetch is the job that brings one commit with its submodules to a client's server and writes its files, as a
// user that only this environment has. Both sides of it can be hostile: a Git host and whoever may push, because Git has
// had flaws that run code from a repository, and SHISO's own request. So an address counts only when it is on the list
// that lies on the server, and nothing here is root's. What it writes is no release yet: the place job copies the
// files, looks at each and counts them itself.
package fetch

import "io"

// Allowed is what this server lets the environment have.
type Allowed struct {
	Environment int64
	Repository  string   // the main one
	Submodules  []string // the others
	HostKeys    []string // HOST TYPE KEY, as in a known_hosts file
}

// List is the server's own list. It is read from a file in which only root can write, and any doubt is an error.
type List interface {
	Allowed() (Allowed, error)
}

// Job is one run.
type Job struct {
	List    List
	Request string // the folder where the agent leaves the request and hands over the keys
	Agent   string // the user of the agent
	Store   string // only this environment's fetch user can enter it
	Out     io.Writer

	limits limits
}

// limits are what the tests change.
type limits struct {
	Version   int64  // bytes of the files of one version, 0: 5 GB
	Authority string // the certificates that a Git host over HTTPS may have, "" for the system's
	Programs  string // the folders with Git and ssh, "" for the system's
}

// Run is not built yet.
func (j Job) Run() int { write(j.Out, Line{Event: "failed", Error: "not_built"}); return 1 }
