package jobs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// The setup job runs the functions of the commands `job allow` and `job remove`. For a look it stops where they would
// ask "Type yes", and what they printed until then goes to SHISO. For an order it says yes in place of the
// administrator, and only when they print exactly the text that the order names: the one that a person read.

const (
	setupName   = "shiso-job-setup-server"
	setupDir    = "/var/lib/shiso-setup" // root's alone: the last text in full
	lastPath    = setupDir + "/last.txt"
	machineFile = "/etc/machine-id"
)

var (
	errLooked  = errors.New("only a look")
	errChanged = errors.New("the server is not as it was when a person read about it")
)

// RunSetup is `job run setup`: the body of the unit.
func RunSetup(out io.Writer) int { return here.runSetup(out) }

func (s server) runSetup(w io.Writer) int {
	out := deploy.Output{W: w}
	r, asked, err := s.takeSetup()
	if r.ID != "" {
		out.Start(r.ID)
	}
	if err != nil {
		out.Fail("bad_request")
		return 1
	}
	if !asked {
		out.Done(nil)
		return 0
	}
	out.Done(s.answer(context.Background(), r))
	return 0
}

func (s server) takeSetup() (setup.Request, bool, error) {
	folder, err := s.openOwn(RequestFolder(setupName+".service"), false)
	if err != nil {
		return setup.Request{}, false, err
	}
	defer folder.Close()
	return setup.Take(folder)
}

// answer does what is asked. The lock is held from before the yes is read until the end, so that a removal of the yes is
// followed by nothing. Without a yes the lock is not touched: that removal waits for it.
func (s server) answer(ctx context.Context, r setup.Request) deploy.Result {
	if err := s.needsYes(); err != nil {
		return refused(err)
	}
	lock, err := s.lockServer()
	if err != nil {
		return deploy.Result{"result": {"busy"}}
	}
	defer lock.Close()
	if err := s.needsYes(); err != nil {
		return refused(err)
	}
	if r.Look != nil {
		return s.lookAt(ctx, r.Environment, *r.Look)
	}
	return s.obey(ctx, r)
}

func refused(err error) deploy.Result {
	return deploy.Result{"result": {"refused"}, "reason": {plain(err.Error())}}
}

func (s server) lookAt(ctx context.Context, environment int64, l setup.Look) deploy.Result {
	if err := statement.ValidSetup(environment, l.EnvironmentKind, l.Setup); err != nil {
		return refused(err)
	}
	s.approve = func() error { return errLooked }
	var shown screen
	err := s.part(ctx, environment, l.EnvironmentKind, l.Setup, &shown)
	ready := errors.Is(err, errLooked)
	if ready {
		err = nil
	}
	if kept := s.keepLast(environment, l.Setup, &shown, err); kept != nil {
		return refused(fmt.Errorf("the text cannot be kept on the server: %w", kept))
	}
	if err != nil {
		return refused(err)
	}
	answer := deploy.Result{"result": {"nothing"}, deploy.Text: shown.lines()}
	if ready {
		answer["result"] = []string{"ready"}
	}
	if shown.others != "" {
		answer["others"] = []string{shown.others}
	}
	return answer
}

func (s server) obey(ctx context.Context, r setup.Request) deploy.Result {
	order, err := s.verified(r)
	if err != nil {
		return refused(err)
	}
	o, approved := *order.Setup, false
	var shown screen
	s.approve = func() error {
		if setup.Sum(shown.lines()) != o.Seen {
			return errChanged
		}
		// Now, and not before: an environment without records has them in its text, as something to be made.
		if err := s.useUp(order); err != nil {
			return err
		}
		approved = true
		return nil
	}
	err = s.part(ctx, order.Environment, order.EnvironmentKind, o, &shown)
	s.keepLast(order.Environment, o, &shown, err) // for whoever looks into it later: the answer does not depend on it
	switch {
	case err == nil && approved:
		return deploy.Result{"result": {"done"}}
	case err == nil:
		return deploy.Result{"result": {"nothing"}}
	case errors.Is(err, errChanged):
		return deploy.Result{"result": {"changed"}}
	case errors.Is(err, deploy.ErrLocked):
		return deploy.Result{"result": {"busy"}}
	case approved: // something may be written: a second run finishes it
		return deploy.Result{"result": {"failed"}, "reason": {plain(err.Error())}}
	}
	return refused(err)
}

// part runs the function of a command with arguments that this program builds.
func (s server) part(ctx context.Context, environment int64, kind string, o statement.Setup, out io.Writer) error {
	if environment == 0 {
		return errors.New("this version of the agent sets up nothing for the whole server from SHISO: update the agent")
	}
	if err := s.agentAsIs(ctx); err != nil {
		return err
	}
	if o.Part == "service" {
		return s.allowService(ctx, environment, o, out)
	}
	if o.Action == "allow" {
		if err := s.othersService(environment, o.Unit); err != nil {
			return err
		}
	}
	switch o.Part {
	case "backup":
		return s.backupPart(ctx, environment, o, out)
	case "restoretest":
		return s.restorePart(ctx, environment, o, out)
	}
	name := fmt.Sprintf("e%d", environment)
	lists, err := s.lists()
	if err != nil {
		return err
	}
	var there *List
	for _, l := range lists {
		if l.Environment == environment {
			there, name = &l, l.Name // one that was named by hand keeps its name
		}
	}
	if err := s.idle(ctx, List{Name: name}.unitName()); err != nil {
		return err
	}
	if o.Action == "remove" {
		if there == nil || there.systemd() != o.Unit {
			return fmt.Errorf("deploys to %s are not set up for environment %d", o.Unit, environment)
		}
		s.ticks = &o
		return s.removeDeploy(ctx, []string{"--name", name}, strings.NewReader(""), out)
	}
	args := []string{"--name", name, "--environment", fmt.Sprint(environment), "--kind", kind, "--unit", o.Unit, "--repository", o.Deploy.Repository}
	for option, values := range map[string][]string{"--also": o.Deploy.Also, "--submodule": o.Deploy.Submodules, "--host-key": o.Deploy.HostKeys} {
		for _, v := range values { // the options are sorted again where they are read
			args = append(args, option, v)
		}
	}
	if o.Deploy.AcceptsRules {
		args = append(args, "--accept-rules")
	}
	conf, err := s.helperConfig()
	if err != nil {
		return err
	}
	s.ticks = &o
	return s.allowDeploy(ctx, args, conf.AgentUser, strings.NewReader(""), out)
}

// backupPart is the backup of one database: its job is named by the numbers that SHISO has for both.
func (s server) backupPart(ctx context.Context, environment int64, o statement.Setup, out io.Writer) error {
	u := backupUnit{Name: fmt.Sprintf("e%d-d%d", environment, o.Backup.DatabaseNumber), Service: o.Unit, Database: o.Backup.Database}
	if err := s.idle(ctx, u.unit()); err != nil {
		return err
	}
	s.ticks = &o
	if o.Action == "remove" {
		if !s.hasUnit(u.unit()) {
			return s.allowService(ctx, environment, o, out)
		}
		there := slices.ContainsFunc(s.installed(), func(j installedJob) bool {
			return j.unit == u.unit() && j.description == Owner(o.Unit)+" database "+u.Database
		})
		if !there {
			return fmt.Errorf("backups of %s from %s are not set up for environment %d", u.Database, o.Unit, environment)
		}
		return s.removeBackup(ctx, u, strings.NewReader(""), out)
	}
	y, err := s.readYes()
	if err != nil {
		return err
	}
	u.Folder = y.Backups + "/" + u.Name
	conf, err := s.helperConfig()
	if err != nil {
		return err
	}
	return s.allowBackup(ctx, u, fmt.Sprint(environment), conf.AgentUser, strings.NewReader(""), out)
}

func (s server) helperConfig() (helper.Config, error) {
	raw, err := os.ReadFile(s.at(helper.DefaultConfig))
	if err != nil {
		return helper.Config{}, err
	}
	return helper.ParseConfig(string(raw))
}

// verified is the order, when its signature, its agent, its machine, its environment, its end and its number are right.
func (s server) verified(r setup.Request) (statement.Statement, error) {
	y, err := s.readYes()
	if err != nil {
		return statement.Statement{}, err
	}
	agent, machine, err := s.identity()
	if err != nil {
		return statement.Statement{}, err
	}
	var state deploy.State
	if r.Environment != 0 {
		if state, err = s.readState(List{Environment: r.Environment}); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return statement.Statement{}, err
		}
	}
	order, err := statement.Verify([]byte(r.Order.Statement), r.Order.Signature, statement.Server{Keys: strings.Join(y.Keys, ","), Takes: statement.KindSetup,
		ForServer: r.Environment == 0, AgentID: agent, MachineID: machine, Environment: r.Environment, LastNumber: max(state.Floor(s.now()), y.LowestNumber)}, s.now())
	if errors.Is(err, statement.ErrOldNumber) {
		err = fmt.Errorf("%w. After a removal typed on the server a new set-up waits up to %d minutes", err, int(removalAhead.Minutes()))
	}
	return order, err
}

var machine = regexp.MustCompile(`^[0-9a-f]{32}$`)

// identity is which agent this server has, from the file that the installer writes where the agent cannot. A disk that was
// copied to another machine has the file of the first one.
func (s server) identity() (agentID, machineID string, err error) {
	raw, err := s.readOwn(enrolledPath)
	if err != nil {
		return "", "", fmt.Errorf("nobody can say which agent this server has: %w. Install the agent again", err)
	}
	var who struct {
		AgentID   string `json:"agent_id"`
		MachineID string `json:"machine_id"`
	}
	if json.Unmarshal(raw, &who) != nil || who.AgentID == "" || !machine.MatchString(who.MachineID) {
		return "", "", fmt.Errorf("%s is not as the installer writes it: install the agent again", enrolledPath)
	}
	now, _, err := s.readSmall(machineFile, 0)
	if text := strings.TrimSpace(string(now)); err == nil && machine.MatchString(text) && text != who.MachineID {
		return "", "", errors.New("this is another machine than the one that was enrolled in SHISO: enrol it again")
	} else if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return "", "", err
	}
	return who.AgentID, who.MachineID, nil
}

// useUp writes the number of the order down, so that it counts once. A deploy may have taken a higher number since the
// order was checked: then this one does not count (deploy.State.Use).
func (s server) useUp(order statement.Statement) error {
	l := List{Environment: order.Environment}
	lock, err := s.lockRecords(l)
	if err != nil {
		return err
	}
	defer lock.Close()
	state, err := s.recordedState(l)
	if err != nil {
		return err
	}
	// Again: a deploy may have taken a higher number since the order was checked.
	if state, err = state.Use(order.Number, s.now()); err != nil {
		return err
	}
	return s.writeState(l, state)
}

// typed says that a person runs this command: no setup under an order, and not `job remove server`.
func (s server) typed() bool { return s.ticks == nil && !s.taking }

// removedByHand ends every order that was signed before a typed removal: it could set up again what goes now. A setup
// that takes something away, and `job remove server`, which takes the yes, are not typed removals.
func (s server) removedByHand(environment int64) error {
	if !s.typed() {
		return nil
	}
	return s.useNumber(environment, s.removalNumber())
}

// removedByHandOf is removedByHand for the number as a job's name or description has it. One that was allowed by
// hand may name no number, and no order was signed for it.
func (s server) removedByHandOf(environment string) error {
	id, err := strconv.ParseInt(environment, 10, 64)
	if err != nil {
		return nil
	}
	return s.removedByHand(id)
}

// useNumber raises the environment's last number under the lock of its records. A deploy job that runs has it.
func (s server) useNumber(environment, number int64) error {
	l := List{Environment: environment}
	lock, err := s.lockRecords(l)
	if err != nil {
		return err
	}
	defer lock.Close()
	return s.writeNumber(l, number)
}

// removalAhead is how far a typed removal's number lies ahead of the clock: also an order that was signed where the
// clock is a little fast is older then.
const removalAhead = 10 * time.Minute

func (s server) removalNumber() int64 { return s.now().Add(removalAhead).UnixMilli() }

// writeNumber is useNumber for who holds that lock. A number that cannot become the last one is still kept as used.
func (s server) writeNumber(l List, number int64) error {
	state, err := s.recordedState(l)
	if err != nil {
		return err
	}
	if next, err := state.Use(number, s.now()); err == nil {
		state = next
	} else {
		state = state.Keep(number)
	}
	return s.writeState(l, state)
}

// recordedState is the environment's state, or that of one which has none yet.
func (s server) recordedState(l List) (deploy.State, error) {
	state, err := s.readState(l)
	if errors.Is(err, fs.ErrNotExist) {
		return deploy.NoState(), nil
	}
	return state, err
}

func (s server) writeState(l List, state deploy.State) error {
	return writeFile(s.at(l.stateFolder()+"/"+deploy.StateFile), state.Text(), 0o600)
}

// screen is what a function shows. A line that an administrator could paste is for the server alone: whoever takes over
// SHISO could show one of his own in its place.
type screen struct {
	full, sent bytes.Buffer
	others     string // how many things beyond the environment its code reaches; "" when nothing looked
}

func (s *screen) Write(b []byte) (int, error) {
	s.full.Write(b)
	return s.sent.Write(b)
}

func (s *screen) lines() []string { return linesOf(s.sent.String()) }

func linesOf(text string) (all []string) {
	for _, l := range strings.Split(strings.Trim(text, "\n"), "\n") {
		all = append(all, plain(l))
	}
	return all
}

const seeLast = "The lines for this stand on the server: sudo shiso-agent job last"

// paste prints lines that an administrator can use, on his terminal or into the last text.
func paste(out io.Writer, lines string) {
	if s, ok := out.(*screen); ok {
		fmt.Fprintln(&s.full, lines)
		fmt.Fprintln(&s.sent, "  "+seeLast)
		return
	}
	fmt.Fprintln(out, lines)
}

// withLines is a refusal with such lines. Its text leaves them out.
type withLines struct {
	error
	lines string
}

func (w withLines) Unwrap() error { return w.error }

// onTerminal is an error as the administrator reads it at the server: in one line, and then the lines that help.
func onTerminal(err error) string {
	text := plain(err.Error())
	if w, ok := errors.AsType[withLines](err); ok {
		text = strings.Replace(text, seeLast, "These lines help", 1)
		for _, l := range linesOf(w.lines) {
			text += "\n  " + l
		}
	}
	return text
}

func (s server) keepLast(environment int64, o statement.Setup, shown *screen, failed error) error {
	var b strings.Builder
	host, _ := os.Hostname()
	fmt.Fprintf(&b, "%s, %s, environment %d, %s, %s, %s\n\n", s.now().UTC().Format(time.RFC3339), plain(host), environment, o.Part, o.Action, o.Unit)
	for _, l := range linesOf(shown.full.String()) {
		fmt.Fprintln(&b, l)
	}
	if failed != nil {
		fmt.Fprintf(&b, "\n%s\n", onTerminal(failed))
	}
	if err := s.parents(lastPath); err != nil {
		return err
	}
	return writeFile(s.at(lastPath), b.String(), 0o600)
}

// last is `job last`.
func (s server) last(out io.Writer) error {
	raw, err := s.readOwn(lastPath)
	if errors.Is(err, fs.ErrNotExist) {
		return errors.New("SHISO has not looked at an environment of this server yet")
	}
	if err != nil {
		return err
	}
	_, err = fmt.Fprintf(out, "%s\nThis is what SHISO asked for last. These lines are this server's own: paste nothing from a page of SHISO's.\n", raw)
	return err
}

// agentAsIs: a setup that has to restart the agent would lose its answer. `job allow server` prepares the agent for it.
func (s server) agentAsIs(ctx context.Context) error {
	text, _ := os.ReadFile(s.at(agentDropIn))
	unread, err := s.unread(ctx, agentUnit)
	if err != nil {
		return err
	}
	if string(text) != agentDropInText || unread {
		return errors.New("the agent on this server is not ready for this. On the server: sudo shiso-agent job allow server, with the key that it has")
	}
	return nil
}

// setupFolders are those that the setup job needs, with their owner.
func (s server) setupFolders(ctx context.Context) ([]folder, error) {
	conf, err := s.helperConfig()
	if err != nil {
		return nil, err
	}
	agent, err := s.account(ctx, conf.AgentUser)
	if err != nil {
		return nil, err
	}
	root, group := fmt.Sprint(s.uid), fmt.Sprint(s.gid)
	return []folder{{requestDir, root, group, 0o755}, {RequestFolder(setupName + ".service"), agent.uid, group, 0o750}, {setupDir, root, group, 0o700}}, nil
}

// setupIsThere: the setup job is as this version makes it.
func (s server) setupIsThere(ctx context.Context) bool {
	folders, err := s.setupFolders(ctx)
	for _, f := range folders {
		info, missing := os.Lstat(s.at(f.path))
		err = errors.Join(err, missing)
		if missing == nil && !info.IsDir() {
			return false
		}
	}
	unit := setupName + ".service"
	text, _ := os.ReadFile(s.at(filepath.Join(unitDir, unit)))
	conf, _ := os.ReadFile(s.at(helper.DefaultConfig))
	listed, wrong := listed(string(conf), unit, true, nil)
	unread, unknown := s.unread(ctx, unit)
	return errors.Join(err, wrong, unknown, s.agentAsIs(ctx)) == nil && string(text) == setupText && listed == string(conf) && !unread
}

// makeSetup installs the setup job. The agent is restarted here, so that no setup has to do it.
func (s server) makeSetup(ctx context.Context) error {
	folders, err := s.setupFolders(ctx)
	if err != nil {
		return err
	}
	for _, f := range folders {
		if err := s.ownFolder(f.path, f.uid, f.gid, f.mode); err != nil {
			return err
		}
	}
	unit := setupName + ".service"
	if err := replaceFile(s.at(filepath.Join(unitDir, unit)), setupText); err != nil {
		return err
	}
	return s.startable(ctx, unit)
}

// The setup job is root and as strong as root: it makes users, folders and units. What holds it is not this sandbox but
// a signed program, orders of a fixed form, and no path that an order could name. It has no network and no Docker, it
// ends after five minutes, and there is one of it. A stop ends it at once: a removal of the yes waits for that. Whoever it
// asks answers through a socket of this server; AF_NETLINK is the kernel's, for the programs that make users.
const setupText = `# Made by "shiso-agent job allow server". Run that command again to change it.
[Unit]
Description=SHISO setup of environments
After=postgresql.service

[Service]
Type=exec
ExecStart=/usr/local/bin/shiso-agent job run setup
RuntimeMaxSec=5min
TimeoutStopSec=10
MemoryMax=512M
MemorySwapMax=0
TasksMax=64
KillMode=control-group
UMask=0022

ProtectSystem=true
ProtectHome=read-only
InaccessiblePaths=-/run/docker.sock
PrivateTmp=yes
PrivateDevices=yes
IPAddressDeny=any
RestrictAddressFamilies=AF_UNIX AF_NETLINK
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_AUDIT_WRITE CAP_CHOWN CAP_DAC_OVERRIDE CAP_FOWNER CAP_FSETID CAP_SETGID CAP_SETUID CAP_SYS_PTRACE
AmbientCapabilities=
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
`
