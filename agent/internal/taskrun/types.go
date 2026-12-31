package taskrun

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/discover"
)

// RunContext is what an effect gets.
type RunContext struct {
	TaskID       string
	Args         map[string]any
	StateDir     string
	AgentVersion string
	Resource     string // the envelope's resource: a state-changing step is limited to it
	ProbeTargets string // the host's own list of probe targets (config probe_targets_path)
	// Secrets asks SHISO for the values this task's job needs (section 6.6). They belong in memory only:
	// never in the output, an error, a file or a command line.
	Secrets func(ctx context.Context) (map[string]string, error)
}

// Type is one entry of the agent's compiled-in registry. Whether a type mutates is decided here,
// never by the envelope (section 11).
type Type struct {
	Name         string
	Version      int
	Mutation     bool
	Timeout      time.Duration
	ValidateArgs func(args map[string]any) error
	// Run returns the output. With an error, the map is what is still known; it goes out beside the message.
	Run func(ctx context.Context, rc RunContext) (map[string]any, error)
}

// Registry is the v1 type set, keyed by name.
func Registry() map[string]Type {
	return map[string]Type{
		"host.facts": {Name: "host.facts", Version: 1, Mutation: false, Timeout: 30 * time.Second,
			ValidateArgs: noArgs, Run: hostFacts},
		"discover.systemd":     discovery("discover.systemd", discover.Systemd),
		"discover.compose":     discovery("discover.compose", discover.Compose),
		"discover.odoo_files":  discovery("discover.odoo_files", discover.OdooFiles),
		"discover.edge":        discovery("discover.edge", discover.Edge),
		"core.service.restart": serviceType("restart"),
		"core.service.start":   serviceType("start"),
		"core.service.stop":    serviceType("stop"),
		"core.backup.start":    backupStart(),
		"core.backup.status":   backupStatus(),
		"core.backup.cancel":   backupCancel(),
		"core.deploy.check":    deployCheck(),
		"core.setup.look":      setupLook(),
		"core.setup.apply":     setupApply(),
		"core.deploy.facts":    deployFacts(),
		"core.transfer.test":   transferTest(),
		"core.transfer.send":   transferSend(),
		"core.transfer.cancel": transferCancel(),
		"core.transfer.status": transferStatus(),
		"core.fetch.start":     fetchStart(),
		"core.fetch.status":    fetchStatus(),
		"core.place.start":     placeStart(),
		"core.place.status":    placeStatus(),
		"noop.marker": {Name: "noop.marker", Version: 1, Mutation: true, Timeout: 150 * time.Second,
			ValidateArgs: markerArgs, Run: runMarker},
	}
}

func noArgs(args map[string]any) error {
	if len(args) != 0 {
		return fmt.Errorf("this type takes no arguments")
	}
	return nil
}

const maxMarkerSleep = 120_000 // ms

var markerNameRe = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,31}$`)

// noop.marker v1 args: {"name": "<[a-z0-9][a-z0-9_-]{0,31}>", "sleep_ms": 0..120000 (optional)}.
// The name becomes a file name, so it is held to a tight character set; sleep_ms lets a test
// keep the effect running long enough to be killed in the middle.
func markerArgs(args map[string]any) error {
	for k := range args {
		if k != "name" && k != "sleep_ms" {
			return fmt.Errorf("unknown argument %q", k)
		}
	}
	if name, ok := args["name"].(string); !ok || !markerNameRe.MatchString(name) {
		return fmt.Errorf("name must match %s", markerNameRe)
	}
	if v, present := args["sleep_ms"]; present {
		if n, ok := v.(int64); !ok || n < 0 || n > maxMarkerSleep {
			return fmt.Errorf("sleep_ms must be an integer from 0 to %d", maxMarkerSleep)
		}
	}
	return nil
}

// runMarker is the mutation used to exercise the journal and fencing. Each execution first
// appends one line to markers/<name>.runs (so a second execution of the same task is visible
// even though it would write the same marker), waits sleep_ms (the window for a kill -9), then
// writes markers/<name> holding the task id, replacing any earlier marker atomically.
func runMarker(ctx context.Context, rc RunContext) (map[string]any, error) {
	name, _ := rc.Args["name"].(string)
	sleep, _ := rc.Args["sleep_ms"].(int64)
	dir := filepath.Join(rc.StateDir, "markers")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	runs, err := os.OpenFile(filepath.Join(dir, name+".runs"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return nil, err
	}
	_, werr := fmt.Fprintf(runs, "%s %s\n", rc.TaskID, time.Now().UTC().Format(time.RFC3339Nano))
	if werr == nil {
		werr = runs.Sync()
	}
	if cerr := runs.Close(); werr == nil {
		werr = cerr
	}
	if werr != nil {
		return nil, werr
	}
	select {
	case <-time.After(time.Duration(sleep) * time.Millisecond):
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	tmp, err := os.CreateTemp(dir, name+".tmp-*")
	if err != nil {
		return nil, err
	}
	_, werr = tmp.WriteString(rc.TaskID + "\n")
	if werr == nil {
		werr = tmp.Sync()
	}
	if cerr := tmp.Close(); werr == nil {
		werr = cerr
	}
	if werr == nil {
		werr = os.Rename(tmp.Name(), filepath.Join(dir, name))
	}
	if werr != nil {
		os.Remove(tmp.Name())
		return nil, werr
	}
	return map[string]any{"marker": name, "sleep_ms": sleep}, nil
}

// trim cuts s to at most max bytes and makes sure the rest is valid UTF-8.
func trim(s string, max int) string {
	if len(s) > max {
		s = s[:max]
	}
	return strings.ToValidUTF8(s, "")
}

// LongestTimeout is the largest Timeout among types: the agent's shutdown wait must cover it.
func LongestTimeout(types map[string]Type) time.Duration {
	var longest time.Duration
	for _, t := range types {
		longest = max(longest, t.Timeout)
	}
	return longest
}
