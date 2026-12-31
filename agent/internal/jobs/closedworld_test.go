package jobs

// A server with an Odoo that can be closed: systemctl stops and starts it, the mark keeps it from starting, and it
// answers on a real port of this machine. The clock moves only when the job waits.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"os"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	stateFolder41 = "/var/lib/shiso-deploy/41"
	copies41      = stateFolder41 + "/copies.json"
	inUsePath41   = stateFolder41 + "/inuse.json"
	noPause       = "server has no field pause func(context.Context, time.Duration) error: every wait goes through it, and every limit is counted on s.now"
)

// ourUnits run as Odoo's user in cgroups of their own: they live on when the job that started them is killed.
var ourUnits = []string{"shiso-job-try-e41.service", "shiso-job-try-copy-e41.service", "shiso-job-try-update-e41.service", "shiso-job-facts-pending-e41.service"}

type closing struct {
	*deploying
	pid, port int
	inode     uint64
	conf      string // odoo.conf as it is before any change

	mu      sync.Mutex
	silent  map[string]bool // releases whose Odoo answers 500 on /web/health
	clock   time.Time
	paused  bool // the server has the seam
	waited  time.Duration
	stuck   map[string]bool   // units that stop does not stop
	lingers bool              // Odoo says it has stopped, and a process stays
	onStart func()            // in place of what a start of Odoo does
	seen    func(call string) // before each program is carried out
	noLimit []string          // programs of root's that were started without an end
}

func closedWorld(t *testing.T) *closing {
	t.Helper()
	c := &closing{deploying: deployable(t), pid: os.Getpid(), silent: map[string]bool{}, stuck: map[string]bool{}}
	d := c.deploying
	d.runsNow()

	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c.mu.Lock()
		silent := c.silent[c.runs()]
		c.mu.Unlock()
		if r.URL.Path != "/web/health" || silent {
			w.WriteHeader(http.StatusInternalServerError)
			return
		}
		fmt.Fprint(w, `{"status": "pass"}`)
	})}
	go server.Serve(listener)
	t.Cleanup(func() { server.Close() })
	c.port = listener.Addr().(*net.TCPAddr).Port
	// Through the raw connection: File() would make the listener a blocking one, which Close cannot end.
	raw, err := listener.(*net.TCPListener).SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	var st syscall.Stat_t
	var stat error
	if err := errors.Join(raw.Control(func(fd uintptr) { stat = syscall.Fstat(int(fd), &st) }), stat); err != nil {
		t.Fatal(err)
	}
	c.inode = st.Ino
	c.listens("0100007F", c.pid)

	c.settings("http_port = " + strconv.Itoa(c.port) + "\nhttp_interface = 127.0.0.1\n")
	c.running()
	d.checked()

	c.clock = d.s.now()
	c.s.now = func() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.clock }
	c.seam()
	c.wrap()
	d.calls = nil
	return c
}

// settings adds lines to odoo.conf.
func (c *closing) settings(lines string) {
	c.write(odooConf, c.read(odooConf)+lines)
	c.conf = c.read(odooConf)
}

// listens plants what the kernel says of the listening socket: its table, and the file of the process that has it.
func (c *closing) listens(address string, pid int) {
	c.t.Helper()
	c.write("/proc/net/tcp", "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"+
		fmt.Sprintf("   0: %s:%04X 00000000:0000 0A 00000000:00000000 00:00000000 00000000  4041        0 %d 1 0000000000000000 100 0 0 10 0\n", address, c.port, c.inode))
	c.write("/proc/net/tcp6", "  sl  local_address remote_address st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n")
	for _, p := range []int{c.pid, pid} {
		os.MkdirAll(c.s.at("/proc/"+strconv.Itoa(p)+"/fd"), 0o755)
		os.Remove(c.s.at("/proc/" + strconv.Itoa(p) + "/fd/7"))
	}
	if err := os.Symlink(fmt.Sprintf("socket:[%d]", c.inode), c.s.at("/proc/"+strconv.Itoa(pid)+"/fd/7")); err != nil {
		c.t.Fatal(err)
	}
}

// running makes Odoo's unit one that runs, with this process as its main process.
func (c *closing) running() {
	pid := strconv.Itoa(c.pid)
	command := c.python + "/python3 /opt/odoo/odoo-bin -c " + odooConf
	u := c.units[odoo]
	u["ActiveState"], u["MainPID"], u["ControlGroup"] = "active", pid, "/system.slice/"+odoo
	c.write("/proc/"+pid+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
	c.write("/proc/"+pid+"/environ", "LANG=C\x00HOME=/x\x00")
	c.runsAs(pid, "4041")
	c.write("/sys/fs/cgroup/system.slice/"+odoo+"/cgroup.procs", pid+"\n")
}

func (c *closing) stopped() {
	c.stop(odoo)
	os.Remove(c.s.at("/sys/fs/cgroup/system.slice/" + odoo + "/cgroup.procs"))
}

func (c *closing) active() bool { return c.units[odoo]["ActiveState"] == "active" }

func (c *closing) marked() bool {
	_, err := os.Lstat(c.s.at(closedMark))
	return !errors.Is(err, fs.ErrNotExist)
}

func (c *closing) mark() { c.write(closedMark, "") }

// runs is the release that "current" leads to.
func (c *closing) runs() string {
	link, _ := os.Readlink(c.s.at(env41 + "/current"))
	return strings.TrimPrefix(link, "releases/")
}

// seam gives the job a clock that moves only when it waits.
func (c *closing) seam() {
	field := reflect.ValueOf(&c.s).Elem().FieldByName("pause")
	pause := func(ctx context.Context, d time.Duration) error {
		c.mu.Lock()
		defer c.mu.Unlock()
		c.clock = c.clock.Add(max(d, time.Millisecond))
		c.waited += max(d, time.Millisecond)
		if c.waited > 48*time.Hour {
			c.t.Error("the job waits without an end")
			panic("endless wait")
		}
		return ctx.Err()
	}
	if field.IsValid() && field.Type() == reflect.TypeOf(pause) {
		reflect.NewAt(field.Type(), unsafe.Pointer(field.UnsafeAddr())).Elem().Set(reflect.ValueOf(pause))
		c.paused = true
	}
}

func (c *closing) needsPause() {
	c.t.Helper()
	if !c.paused {
		c.t.Fatal(noPause)
	}
}

// wrap carries out what stops and starts units, and notes each program that was given no end.
func (c *closing) wrap() {
	run := c.s.run
	c.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		call := name + " " + strings.Join(args, " ")
		if _, ok := ctx.Deadline(); !ok && uid == 0 {
			c.noLimit = append(c.noLimit, call)
		}
		if c.seen != nil {
			c.seen(call)
		}
		if name != "systemctl" {
			return run(ctx, uid, name, args...)
		}
		var units []string
		for _, a := range args[1:] {
			if strings.HasSuffix(a, ".service") {
				units = append(units, a)
			}
		}
		switch args[0] {
		case "stop":
			c.calls = append(c.calls, call)
			var err error
			for _, unit := range units {
				switch {
				case c.stuck[unit]:
					err = errors.New("exit status 1")
				case unit == odoo:
					if c.lingers {
						c.units[odoo]["ActiveState"], c.units[odoo]["MainPID"] = "inactive", "0"
					} else {
						c.stopped()
					}
				case c.units[unit] == nil:
					err = errors.New("exit status 5") // systemd: the unit is not loaded
				default:
					c.stop(unit)
				}
			}
			return "", err
		case "start":
			if !slices.Contains(units, odoo) {
				break
			}
			c.calls = append(c.calls, call)
			switch {
			case c.marked(): // ConditionPathExists: systemctl ends well and nothing starts
			case c.onStart != nil:
				c.onStart()
			default:
				c.running()
			}
			return "", nil
		case "is-active":
			if len(units) == 1 && c.units[units[0]] != nil {
				c.calls = append(c.calls, call)
				if state := c.units[units[0]]["ActiveState"]; state != "active" {
					return state + "\n", errors.New("exit status 3")
				}
				return "active\n", nil
			}
		}
		return run(ctx, uid, name, args...)
	}
}

// stays makes one of the job's own units one that does not end.
func (c *closing) stays(unit string) {
	if c.units[unit] == nil {
		c.service(unit, "odoo", "/usr/local/bin/shiso-agent job run")
	}
	c.units[unit]["ActiveState"] = "deactivating"
	c.stuck[unit] = true
}

// anOrder is a whole order with a change of odoo.conf, or without one.
func (c *closing) anOrder(conf bool) (statement.Statement, string) {
	c.t.Helper()
	var alters []alter
	if conf {
		alters = append(alters, c.addonsPath([]string{currentCode, odooFolder}))
	}
	o := c.order(alters...)
	var s statement.Statement
	if err := json.Unmarshal([]byte(o.Statement), &s); err != nil {
		c.t.Fatal(err)
	}
	return s, hashOf(o)
}

func (c *closing) environment() (List, *deploy.Environment) {
	c.t.Helper()
	l, err := c.s.readList("acme-prod")
	if err != nil {
		c.t.Fatal(err)
	}
	e, err := c.s.openEnvironment(l)
	if err != nil {
		c.t.Fatal(err)
	}
	return l, e
}

func (c *closing) record(r deploy.Run) {
	c.t.Helper()
	c.write(run41, r.Text())
	os.Chmod(c.s.at(run41), 0o600)
}

func aRun(phase string) deploy.Run {
	r := deploy.Run{Version: 1, Order: strings.Repeat("a", 64), Operation: agentID, Phase: phase, AcceptedAt: "2027-01-15T07:59:00Z", WasRunning: true, Direction: "deploy"}
	if phase != deploy.RunAccepted {
		r.ClosedAt = "2027-01-15T07:59:30Z"
	}
	if phase == deploy.RunOpened {
		r.OpenedAt = "2027-01-15T07:59:50Z"
	}
	return r
}

// cut leaves the server as a run in this phase that has switched to r2: the change is written and not finished. The
// mark and Odoo are for the caller.
func (c *closing) cut(phase string, conf bool) {
	c.t.Helper()
	order, hash := c.anOrder(conf)
	l, e := c.environment()
	if conf {
		e.Conf = l.Conf
	}
	if err := e.Accept(order); err != nil {
		c.t.Fatal(err)
	}
	if err := e.Apply(order); err != nil {
		c.t.Fatal(err)
	}
	r := aRun(phase)
	r.Order, r.Number = hash, order.Number
	c.record(r)
	c.calls = nil
}

// closedDown: Odoo is stopped and the mark keeps it so.
func (c *closing) closedDown() {
	c.mark()
	c.stopped()
}

// withCopies plants the file that names the databases which have a copy.
func (c *closing) withCopies() {
	c.write(copies41, `{"version":1,"order":"`+strings.Repeat("a", 64)+`","databases":[{"name":"prod","copy":"shiso-copy-e41-0","old":"shiso-old-e41-0"}]}`+"\n")
	os.Chmod(c.s.at(copies41), 0o600)
}

// boot starts the job as systemd does, without a request. said is what it wrote, for SHISO and for the journal.
func (c *closing) boot() (code int, said string) {
	c.t.Helper()
	var lines []string
	journal := journalOf(c.t, func() { code, lines = c.start() })
	return code, strings.Join(lines, "\n") + "\n" + journal
}

func (c *closing) calledOdoo(verb string) int {
	n := 0
	for _, call := range c.calls {
		f := strings.Fields(call)
		if len(f) > 2 && f[0] == "systemctl" && f[1] == verb && slices.Contains(f, odoo) {
			n++
		}
	}
	return n
}

// ended wants the run to be done, with this outcome.
func (c *closing) ended(outcome string) deploy.Run {
	c.t.Helper()
	r, there := c.runRecord()
	if !there || r.Phase != deploy.RunDone || r.Outcome != outcome {
		c.t.Errorf("run.json: %+v, want done with %s", r, outcome)
	}
	return r
}

// isOpen: Odoo runs this release and nothing keeps it closed.
func (c *closing) isOpen(release string) {
	c.t.Helper()
	if c.marked() || !c.active() || c.runs() != release {
		c.t.Errorf("closed %v, Odoo runs %v, current %q, want open with %s", c.marked(), c.active(), c.runs(), release)
	}
}

// isBack: the files are as before the deploy.
func (c *closing) isBack() {
	c.t.Helper()
	_, e := c.environment()
	if c.runs() != "r1" || c.read(odooConf) != c.conf || e.State.Change != nil {
		c.t.Errorf("current %q, a change %+v, odoo.conf as before %v", c.runs(), e.State.Change, c.read(odooConf) == c.conf)
	}
}

// staysClosed: the way back cannot end. The job ends with 75, so that it is started again in a minute.
func (c *closing) staysClosed(code int) {
	c.t.Helper()
	if !c.marked() || c.calledOdoo("start") != 0 {
		c.t.Errorf("Odoo is not kept closed: mark %v, calls %q", c.marked(), c.calls)
	}
	if r, _ := c.runRecord(); r.Phase == deploy.RunDone {
		c.t.Errorf("the run is done: %+v", r)
	}
	if code != 75 {
		c.t.Errorf("exit code %d, want 75", code)
	}
}
