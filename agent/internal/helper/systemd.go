package helper

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

var unitRe = regexp.MustCompile(`^[A-Za-z0-9@._-]+\.service$`)

// Properties systemd.show may ask for. Deliberately without ExecStart, Environment and
// EnvironmentFile, which carry command lines and secrets.
var allowedProperties = map[string]bool{
	"Id": true, "Description": true, "LoadState": true, "ActiveState": true, "SubState": true,
	"UnitFileState": true, "FragmentPath": true, "DropInPaths": true, "MainPID": true, "ExecMainPID": true,
	"ExecMainStatus": true, "ExecMainCode": true, "Result": true, "NRestarts": true,
	"ActiveEnterTimestamp": true, "InactiveEnterTimestamp": true, "User": true, "Group": true,
	"Type": true, "MemoryCurrent": true, "TasksCurrent": true,
}

var systemctlCandidates = []string{"/usr/bin/systemctl", "/bin/systemctl"}

func findSystemctl() string {
	for _, p := range systemctlCandidates {
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return systemctlCandidates[0]
}

// systemdArgs validates a systemd.show request and returns the argv after the program name. The
// unit comes after `--`, so even a name that starts with a dash cannot become an option; it is
// refused as well.
func systemdArgs(unit string, props []string) ([]string, bool) {
	if len(unit) > 256 || !unitRe.MatchString(unit) || unit[0] == '-' || len(props) == 0 {
		return nil, false
	}
	for i, p := range props {
		if !allowedProperties[p] || slices.Contains(props[:i], p) { // each once, so the list stays short
			return nil, false
		}
	}
	return []string{"--no-pager", "--no-ask-password", "show", "--property=" + strings.Join(props, ","), "--", unit}, true
}

// capped keeps at most max bytes and reports whether it had to drop any.
type capped struct {
	buf  bytes.Buffer // a field, not embedded: io.Copy would use the promoted ReadFrom and skip the cap
	max  int
	over bool
}

func (c *capped) Write(p []byte) (int, error) {
	n := len(p)
	if room := c.max - c.buf.Len(); len(p) > room {
		c.over = true
		p = p[:room]
	}
	c.buf.Write(p)
	return n, nil // never an error or a short write: the process must not block on a full pipe
}

// systemdShow runs `systemctl show` with an argument vector (never a shell) and a minimal
// environment, under the caller's deadline.
func systemdShow(ctx context.Context, systemctl string, req Request) Response {
	args, ok := systemdArgs(req.Unit, req.Properties)
	if !ok {
		return fail(CodeRefused, "unit or property not allowed")
	}
	cmd := exec.CommandContext(ctx, systemctl, args...)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"}
	out, stderr := &capped{max: MaxSystemdBytes}, &capped{max: 4 << 10}
	cmd.Stdout, cmd.Stderr = out, stderr
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			return fail(CodeUnavailable, fmt.Sprintf("systemctl exited with status %d", exit.ExitCode()))
		}
		return fail(CodeUnavailable, "cannot run systemctl")
	}
	if out.over {
		return fail(CodeTooLarge, "systemctl output is over its cap")
	}
	return Response{OK: true, Data: out.buf.Bytes()}
}

// matchLiterally keeps a path from being read as a pattern.
var matchLiterally = strings.NewReplacer(`\`, `\\`, `*`, `\*`, `?`, `\?`, `[`, `\[`)

// readDropIn is file.read for a drop-in. They are not on allow_paths: the one path is read, and only
// when systemd itself, asked here, names it for that unit. The reader's rules are the same, so a link
// that leads anywhere else is refused.
func (s *Server) readDropIn(ctx context.Context, unit, path string) ([]byte, *Error) {
	shown := systemdShow(ctx, s.systemctl, Request{Unit: unit, Properties: []string{"DropInPaths"}})
	if !shown.OK {
		return nil, &Error{shown.Error, shown.Message}
	}
	_, paths, _ := strings.Cut(string(shown.Data), "DropInPaths=")
	paths, _, _ = strings.Cut(paths, "\n")
	if !slices.Contains(strings.Fields(paths), path) || !strings.HasSuffix(path, ".conf") || !strings.HasSuffix(filepath.Dir(path), ".d") {
		return nil, &Error{CodeRefused, notAllowed}
	}
	patterns := []string{matchLiterally.Replace(path)}
	if rest, ok := strings.CutPrefix(path, s.libDir+"/"); ok {
		if lib, err := filepath.EvalSymlinks(s.libDir); err == nil {
			patterns = append(patterns, matchLiterally.Replace(filepath.Join(lib, rest)))
		}
	}
	files := fileReader{patterns: patterns}
	return files.read(path)
}

// MaxUnitListBytes caps the systemctl output systemd.list reads.
const MaxUnitListBytes = 1 << 20

// Unit is one line of `systemctl list-units`: a service unit and its three states.
type Unit struct {
	Name        string `json:"name"`
	Load        string `json:"load"`
	Active      string `json:"active"`
	Sub         string `json:"sub"`
	Description string `json:"description,omitempty"`
}

var stateRe = regexp.MustCompile(`^[a-z-]{1,32}$`)

var listArgs = []string{"--no-pager", "--no-ask-password", "--plain", "--no-legend", "--full", "--all", "--type=service", "list-units"}

// parseUnits keeps the lines that look exactly like a service unit with three state words; anything
// else systemctl prints is dropped, so what reaches the caller is shaped by this function.
func parseUnits(out []byte) []Unit {
	var units []Unit
	for _, line := range strings.Split(string(out), "\n") {
		f := strings.Fields(line)
		if len(f) < 4 || len(f[0]) > 256 || !unitRe.MatchString(f[0]) || f[0][0] == '-' ||
			!stateRe.MatchString(f[1]) || !stateRe.MatchString(f[2]) || !stateRe.MatchString(f[3]) {
			continue
		}
		units = append(units, Unit{Name: f[0], Load: f[1], Active: f[2], Sub: f[3], Description: strings.Join(f[4:], " ")})
	}
	return units
}

// systemdList runs `systemctl list-units --type=service --all` and returns its service units. The
// request carries no arguments at all: what to list is not the caller's choice.
func systemdList(ctx context.Context, systemctl string, req Request) Response {
	if req.Unit != "" || req.Path != "" || req.Method != "" || len(req.Properties) != 0 {
		return fail(CodeRefused, "systemd.list takes no arguments")
	}
	cmd := exec.CommandContext(ctx, systemctl, listArgs...)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"}
	out, stderr := &capped{max: MaxUnitListBytes}, &capped{max: 4 << 10}
	cmd.Stdout, cmd.Stderr = out, stderr
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			return fail(CodeUnavailable, fmt.Sprintf("systemctl exited with status %d", exit.ExitCode()))
		}
		return fail(CodeUnavailable, "cannot run systemctl")
	}
	if out.over {
		return fail(CodeTooLarge, "systemctl output is over its cap")
	}
	units := parseUnits(out.buf.Bytes())
	resp := Response{OK: true, Count: len(units), Units: units}
	if len(units) > MaxListEntries {
		resp.Units, resp.Truncated = units[:MaxListEntries], true
	}
	return resp
}
