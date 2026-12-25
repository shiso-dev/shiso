// Package discover holds the four read-only discovery observations (decisions 0037 to 0039 and
// 0051): systemd, compose, odoo_files and edge. Everything is read through the root helper
// (internal/helper) except /proc, of which the agent user may read what it needs itself.
//
// Rules every file here keeps: a probe extracts an allow-listed set of fields on the host and
// never forwards raw content; a secret-bearing key is reported as {"present": true}; an error
// carries a fixed reason, never a line, a value or a helper message; a failed probe is data (its
// status), not a failed task.
package discover

import (
	"context"
	"errors"
	"io"
	"maps"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// M is a JSON object as the canonical encoder takes it (strings, int64, bool, []any, M).
type M = map[string]any

// Reader is the part of helper.Client the probes use; tests give it a fake.
type Reader interface {
	ReadFile(ctx context.Context, path string) ([]byte, error)
	ListDir(ctx context.Context, path string) (helper.Listing, error)
	DockerGet(ctx context.Context, path string) (int, []byte, error)
	ReadDropIn(ctx context.Context, unit, path string) ([]byte, error)
	SystemdShow(ctx context.Context, unit string, properties ...string) (string, error)
	ListUnits(ctx context.Context) (helper.UnitListing, error)
}

// Env is what a probe may touch: the helper, and /proc (readable by the agent): the command line of a
// process, its user, and who listens on which port.
type Env struct {
	H       Reader
	Cmdline func(pid int64) ([]byte, error)
	Proc    func(name string) (io.ReadCloser, error) // a file below /proc
}

// Default is the production environment: the helper on its default socket and the real /proc.
func Default() Env {
	return Env{H: helper.Client{}, Cmdline: procCmdline, Proc: func(name string) (io.ReadCloser, error) { return os.Open("/proc/" + name) }}
}

func procCmdline(pid int64) ([]byte, error) {
	f, err := os.Open("/proc/" + strconv.FormatInt(pid, 10) + "/cmdline")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return io.ReadAll(io.LimitReader(f, 64<<10))
}

// Per-probe status.
const (
	StatusOK          = "ok"
	StatusDenied      = "denied"
	StatusUnsupported = "unsupported"
	StatusError       = "error"
)

// outcome is how one helper call ended: a status, a fixed detail word and, for a denial, the
// pattern the operator adds to helper.toml.
type outcome struct {
	status  string
	detail  string
	missing string
}

var rank = map[string]int{StatusOK: 0, StatusUnsupported: 1, StatusError: 2, StatusDenied: 3}

// classify maps a helper error. The helper's `refused` is `denied`; `unavailable` is
// `unsupported` (no Docker socket, no systemctl; a stopped daemon looks the same); everything
// else, including a helper that cannot be reached, is `error`. not_found is not an outcome: the
// callers treat an absent file as nothing to report (see isAbsent).
func classify(err error, target string, kind pathKind) outcome {
	var he *helper.Error
	if !errors.As(err, &he) {
		return outcome{StatusError, "helper_unreachable", ""}
	}
	switch he.Code {
	case helper.CodeRefused:
		return outcome{StatusDenied, he.Code, missingPattern(target, kind)}
	case helper.CodeUnavailable:
		return outcome{StatusUnsupported, he.Code, ""}
	}
	return outcome{StatusError, he.Code, ""}
}

// isAbsent says the target is not there: the helper's not_found. The helper answers not_found for
// an allow-listed path even when its directory is missing (/etc/caddy/Caddyfile without Caddy), so
// any refusal is a denial, also on a host whose helper.toml predates a default pattern.
func isAbsent(err error, _ string) bool {
	var he *helper.Error
	return errors.As(err, &he) && he.Code == helper.CodeNotFound
}

func isDirAbsent(err error, dir string) bool { return isAbsent(err, dir) }

type pathKind int

const (
	kindFile  pathKind = iota // a file the operator wants readable: dir/*.ext
	kindExact                 // one named file
	kindDir                   // a directory to list: dir/*
)

// missingPattern is the allow-list pattern that would make target readable. Patterns for family
// files are the directory plus a wildcard with the same extension (for example
// /opt/shop/odoo.conf needs /opt/shop/*.conf); a directory needs dir/*.
func missingPattern(target string, kind pathKind) string {
	switch kind {
	case kindDir:
		return path.Clean(target) + "/*"
	case kindExact:
		return path.Clean(target)
	}
	return path.Join(path.Dir(target), "*"+path.Ext(target))
}

// probes collects the per-probe statuses of one task.
type probes map[string]*probe

type probe struct {
	status, detail string
	missing        map[string]bool
	unread         map[string]bool // of a proxy: the parts of its configuration nobody read
}

func (p probes) get(name string) *probe {
	if p[name] == nil {
		p[name] = &probe{status: StatusOK, missing: map[string]bool{}}
	}
	return p[name]
}

// ok makes sure the probe is listed (status ok unless something worse is noted).
func (p probes) ok(name string) { p.get(name) }

// note keeps the worst outcome per probe (denied, then error, then unsupported) and the union of
// the missing patterns.
func (p probes) note(name string, o outcome) {
	pr := p.get(name)
	if rank[o.status] > rank[pr.status] {
		pr.status, pr.detail = o.status, o.detail
	}
	if o.missing != "" {
		pr.missing[o.missing] = true
	}
}

// skip names a part of a proxy's configuration that was not read. The status stays: the scan is as
// complete as before, only nobody may take the sites it found for all there are.
func (p probes) skip(name, what string) {
	if pr := p.get(name); pr.unread != nil {
		pr.unread[trim(what, 200)] = true
	}
}

func (p probes) value() M {
	out := M{}
	for name, pr := range p {
		v := M{"status": pr.status}
		if pr.detail != "" {
			v["detail"] = pr.detail
		}
		if len(pr.missing) > 0 {
			v["missing"] = anys(slices.Sorted(maps.Keys(pr.missing)), 32)
		}
		out[name] = v
	}
	return out
}

// capList is a bounded list: Count is how many there were, Items the first max of them.
type capList struct {
	items []any
	count int64
	max   int
}

func newCap(max int) *capList { return &capList{items: []any{}, max: max} }

func (l *capList) add(v any) {
	l.count++
	if len(l.items) < l.max {
		l.items = append(l.items, v)
	}
}

func (l *capList) value() M {
	return M{"count": l.count, "truncated": int64(len(l.items)) < l.count, "items": l.items}
}

// maxOutput leaves room under the protocol's 64 KiB for the envelope-independent rest of the result.
const maxOutput = 60 << 10

// fit builds the output and, while it is over the budget, halves the longest list. The count of a
// shortened list stays the full count and its truncated flag turns true, so a reader always sees
// what was left out.
func fit(build func() M, lists ...*capList) (M, error) {
	for {
		out := build()
		b, err := canonicaljson.Marshal(out)
		if err != nil {
			return nil, errors.New("the output cannot be encoded")
		}
		if len(b) <= maxOutput {
			return out, nil
		}
		longest := lists[0]
		for _, l := range lists {
			if len(l.items) > len(longest.items) {
				longest = l
			}
		}
		if len(longest.items) == 0 {
			return nil, errors.New("the output is over its limit")
		}
		longest.items = longest.items[:len(longest.items)/2]
	}
}

func anys(s []string, max int) []any {
	out := []any{}
	for _, v := range s {
		if len(out) == max {
			break
		}
		out = append(out, trim(v, 256))
	}
	return out
}

func trim(s string, max int) string {
	if len(s) > max {
		s = s[:max]
	}
	return strings.ToValidUTF8(s, "")
}
