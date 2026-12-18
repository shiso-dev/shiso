package update

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

const (
	AgentUnit  = "shiso-agent.service"
	HelperUnit = "shiso-agent-helper.service"
)

// UnitState is what the updater watches: systemd's ActiveState and the main process.
type UnitState struct {
	Active  string // "active" while the unit runs; "activating" while systemd waits to restart it
	MainPID int
}

// Services is systemd, as far as the updater needs it. Tests replace it.
type Services interface {
	Stop(unit string) error
	Start(unit string) error
	Restart(unit string) error
	State(unit string) (UnitState, error)
}

// Systemctl runs the real systemctl as an argument vector with a minimal environment.
type Systemctl struct{}

func (Systemctl) run(args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, systemctlPath(), append([]string{"--no-pager", "--no-ask-password"}, args...)...)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C"}
	out, err := cmd.CombinedOutput()
	if err != nil {
		return string(out), fmt.Errorf("systemctl %s: %v: %s", strings.Join(args, " "), err, strings.TrimSpace(string(out)))
	}
	return string(out), nil
}

func (s Systemctl) Stop(unit string) error    { _, err := s.run("stop", unit); return err }
func (s Systemctl) Start(unit string) error   { _, err := s.run("start", unit); return err }
func (s Systemctl) Restart(unit string) error { _, err := s.run("restart", unit); return err }

func (s Systemctl) State(unit string) (UnitState, error) {
	out, err := s.run("show", "--property=ActiveState,MainPID", unit)
	if err != nil {
		return UnitState{}, err
	}
	var st UnitState
	for _, line := range strings.Split(out, "\n") {
		switch k, v, _ := strings.Cut(line, "="); k {
		case "ActiveState":
			st.Active = v
		case "MainPID":
			st.MainPID, _ = strconv.Atoi(v)
		}
	}
	return st, nil
}

// systemctlPath is an absolute path, so that nothing found through PATH runs as root.
func systemctlPath() string {
	for _, p := range []string{"/usr/bin/systemctl", "/bin/systemctl"} {
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return "/usr/bin/systemctl"
}
