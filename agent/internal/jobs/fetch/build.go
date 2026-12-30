package fetch

// Everything in this file is a stand-in until it is built.
import (
	"context"
	"regexp"
)

const mostVersions = 20

type Repository struct {
	Address   string
	HostKeys  []string
	Key       string
	Copy      string
	Work      string
	Filter    string
	Depth     int
	Most      int64
	Authority string
}

func (r Repository) Fetch(context.Context) (map[string]string, error) { return nil, fail("not_built") }

func giveKey(context.Context, string, int, []byte) error { return nil }

type failure struct {
	form *regexp.Regexp
	word string
}

var settings, environment []string
var failures []failure

func sshOptions(known, agent string) [][2]string { return nil }

type git struct{}

func gitIn(copy, work string) *git { return nil }

func writeCommit(ctx context.Context, main *git, commit string, l Allowed, copyOf func(string) *git, out string, most int64) (int, int64, error) {
	return 0, 0, nil
}

func Missing(folders, certificates string) []string { return nil }
