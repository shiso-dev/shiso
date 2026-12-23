package jobs

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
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
	"syscall"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

const (
	listDir  = "/etc/shiso-agent/jobs" // what the administrator said yes to; the job cannot write there
	stateDir = "/var/lib/shiso-deploy" // one folder per environment: what changes with every run
	envDir   = "/opt/shiso/envs"       // one folder per environment: its releases
	maxSmall = 1 << 20                 // of a file that this program reads whole
)

// List is what the server's administrator said yes to for one environment. Every field is always written, so
// a reader can take a missing one for a fault.
type List struct {
	Version           int      `json:"version"`
	Name              string   `json:"name"`
	Environment       int64    `json:"environment"`
	Kind              string   `json:"kind"`
	Service           string   `json:"service"` // as an order names it: systemd:<unit> or docker:<container>
	Also              []string `json:"also"`    // of the same environment, and not an Odoo
	Conf              string   `json:"odoo_conf"`
	Databases         []string `json:"databases"`
	Socket            string   `json:"database_server"` // the folder of its socket, or the name of another server
	Port              int      `json:"database_port"`
	User              string   `json:"user"`
	Role              string   `json:"role"`
	Backups           string   `json:"backup_folder"` // of this service's backup job, "" without one
	Keys              []string `json:"approval_keys"`
	AcceptsRules      bool     `json:"accepts_rules"`
	AcceptsEnterprise bool     `json:"accepts_enterprise"`
	Repository        string   `json:"repository"`
	Submodules        []string `json:"submodules"`
	HostKeys          []string `json:"host_keys"`
}

var (
	environmentKinds = []string{"production", "staging", "development"}
	hostName         = `[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?`
	repositoryPath   = `[A-Za-z0-9_~][A-Za-z0-9._~-]*(/[A-Za-z0-9_~][A-Za-z0-9._~-]*)*`
	// The three ways to write an address. None starts with a hyphen, holds a password or names a program or a file.
	repository  = regexp.MustCompile(`^([a-z_][a-z0-9_-]{0,31}@` + hostName + `:/?|ssh://([a-z_][a-z0-9_-]{0,31}@)?` + hostName + `(:[0-9]{1,5})?/|https://` + hostName + `(:[0-9]{1,5})?/)` + repositoryPath + `$`)
	hostKeyLine = regexp.MustCompile(`^(` + hostName + `|\[` + hostName + `\]:[0-9]{1,5}) ([a-z0-9@.-]{1,64}) ([A-Za-z0-9+/]{16,1000}={0,2})$`)
	serverName  = regexp.MustCompile(`^[A-Za-z0-9]([A-Za-z0-9.:-]{0,251}[A-Za-z0-9])?$`)
)

func (l List) unitName() string { return "shiso-job-deploy-" + l.Name }
func (l List) systemd() string  { return strings.TrimPrefix(l.Service, "systemd:") }
func (l List) folder() string   { return filepath.Join(envDir, strconv.FormatInt(l.Environment, 10)) }
func (l List) python() string   { return l.folder() + "/current/python" }
func (l List) stateFolder() string {
	return filepath.Join(stateDir, strconv.FormatInt(l.Environment, 10))
}
func listPath(name string) string { return listDir + "/deploy-" + name + ".json" }

// checkArguments looks at what comes from the command line, before anything on the server is asked.
func (l List) checkArguments() error {
	bad := func(option, value, form string) error { return fmt.Errorf("%s %q: %s", option, value, form) }
	switch {
	case !jobName.MatchString(l.Name):
		return bad("--name", l.Name, "up to 40 small letters, digits and hyphens")
	case l.Environment < 1 || !environmentID.MatchString(strconv.FormatInt(l.Environment, 10)):
		return bad("--environment", strconv.FormatInt(l.Environment, 10), "not the number of an environment in SHISO")
	case !slices.Contains(environmentKinds, l.Kind):
		return bad("--kind", l.Kind, "one of "+strings.Join(environmentKinds, ", "))
	case !ownService(l.systemd()):
		return bad("--unit", l.systemd(), "not a service that SHISO can change")
	case len(l.Keys) < 1 || len(l.Keys) > 2:
		return errors.New("--approval-key: one key, or two while SHISO changes from one to the other")
	case !repository.MatchString(l.Repository) || strings.Contains(l.Repository, ".."):
		return bad("--repository", l.Repository, "must look like git@host:folder/name.git, ssh://git@host/folder/name.git or https://host/folder/name.git")
	}
	for _, k := range l.Keys {
		if key, err := release.ParseKey(k); err != nil || base64.StdEncoding.EncodeToString(key) != k {
			return bad("--approval-key", k, "not a key of SHISO's")
		}
	}
	for _, m := range l.Submodules {
		if !repository.MatchString(m) || strings.Contains(m, "..") {
			return bad("--submodule", m, "must have the form of --repository")
		}
	}
	for _, k := range l.HostKeys {
		if _, _, err := hostKeyOf(k); err != nil {
			return bad("--host-key", k, "must be HOST TYPE KEY, as in a known_hosts file")
		}
	}
	for _, unit := range l.Also {
		if !ownService(unit) || unit == l.systemd() {
			return bad("--also", unit, "not another service of this environment")
		}
	}
	return nil
}

// ownService: a well-formed name of a service that is neither the system's nor SHISO's own.
func ownService(unit string) bool {
	return service.MatchString(unit) && !strings.Contains(unit, "..") && len(unit) <= 200 && !helper.ServiceRefused(unit)
}

// hostKeyOf splits a line of --host-key and gives the fingerprint as ssh shows it.
func hostKeyOf(line string) (host, fingerprint string, err error) {
	m := hostKeyLine.FindStringSubmatch(line)
	if m == nil {
		return "", "", errors.New("not a host key")
	}
	f := strings.Fields(line)
	raw, err := base64.StdEncoding.Strict().DecodeString(f[2])
	// The key names its own type first, after its length.
	if err != nil || len(raw) < 4 || !strings.HasPrefix(string(raw[4:]), f[1]) || int(binary.BigEndian.Uint32(raw)) != len(f[1]) {
		return "", "", errors.New("not a host key")
	}
	sum := sha256.Sum256(raw)
	return f[0], f[1] + " SHA256:" + base64.RawStdEncoding.EncodeToString(sum[:]), nil
}

// check looks at every value, wherever it came from, before it is written and after it is read.
func (l List) check() error {
	if err := l.checkArguments(); err != nil {
		return err
	}
	if err := checkConf(l.Conf); err != nil {
		return err
	}
	if !filepath.IsAbs(l.Socket) && !serverName.MatchString(l.Socket) || filepath.IsAbs(l.Socket) && checkPath("the socket folder", l.Socket) != nil {
		return fmt.Errorf("the database server %q is not a name that can be used here", l.Socket)
	}
	if len(l.Databases) == 0 {
		return errors.New("no database")
	}
	for _, d := range l.Databases {
		if !database.MatchString(d) || strings.Contains(d, "..") {
			return fmt.Errorf("the database %q does not have a name that Odoo accepts", d)
		}
	}
	for _, name := range []string{l.User, l.Role} {
		if !account.MatchString(name) || strings.Contains(name, "..") {
			return fmt.Errorf("%q is not a name that can be used here", name)
		}
	}
	if l.Backups != "" && checkPath("the backup folder", l.Backups) != nil || l.Port < 1 || l.Port > 65535 || l.Version != 1 {
		return errors.New("a value of the list is not valid")
	}
	if l.Also == nil || l.Submodules == nil || l.HostKeys == nil {
		return errors.New("a list is missing")
	}
	return nil
}

func (l List) text() string {
	b, _ := json.Marshal(l) // strings, numbers and lists of them always marshal
	return string(b) + "\n"
}

// readList is the one way to a list. It answers only for a file that nobody but root can have written, and that
// is exactly what the command writes: a missing, unknown, repeated or wrong field is an error, never a default.
func (s server) readList(name string) (List, error) {
	var l List
	path := listPath(name)
	if !jobName.MatchString(name) {
		return l, fmt.Errorf("%q is not the name of a job", name)
	}
	raw, err := s.readOwn(path)
	if err != nil {
		return l, err
	}
	if json.Unmarshal(raw, &l) != nil || !bytes.Equal([]byte(l.text()), raw) || l.Name != name {
		return List{}, fmt.Errorf("%s is not a list that this version of the agent wrote", path)
	}
	if err := l.check(); err != nil {
		return List{}, fmt.Errorf("%s: %w", path, err)
	}
	return l, nil
}

// readOwn reads a small file in which, and on the way to which, only root can write.
func (s server) readOwn(path string) ([]byte, error) {
	if err := s.parents(path); err != nil {
		return nil, err
	}
	raw, st, err := s.readSmall(path, unix.O_NOFOLLOW)
	if err != nil {
		return nil, err
	}
	if int(st.Uid) != s.uid || st.Mode&0o022 != 0 || st.Nlink != 1 {
		return nil, fmt.Errorf("%s must be a file that only root can write", path)
	}
	return raw, nil
}

// readSmall reads a file that others may have made: a pipe or a device in its place never makes root wait, and what
// is too large is an error. It answers with what the opened file is.
func (s server) readSmall(path string, flags int) ([]byte, *syscall.Stat_t, error) {
	fd, err := unix.Open(s.at(path), unix.O_RDONLY|unix.O_NONBLOCK|unix.O_NOCTTY|unix.O_CLOEXEC|flags, 0)
	if err != nil {
		return nil, nil, &fs.PathError{Op: "open", Path: path, Err: err}
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, nil, err
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.Mode().IsRegular() {
		return nil, nil, fmt.Errorf("%s is not a file", path)
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxSmall+1))
	if err != nil {
		return nil, nil, err
	}
	if len(raw) > maxSmall {
		return nil, nil, fmt.Errorf("%s is too large", path)
	}
	return raw, st, nil
}

// lists are the lists of all environments of this server. One that cannot be read is an error: nobody could
// say what it holds.
func (s server) lists() ([]List, error) {
	files, _ := filepath.Glob(s.at(listDir) + "/deploy-*.json")
	var all []List
	for _, f := range files {
		l, err := s.readList(strings.TrimSuffix(strings.TrimPrefix(filepath.Base(f), "deploy-"), ".json"))
		if err != nil {
			return nil, fmt.Errorf("%w: find out who changed it, then take it away and run this command again", err)
		}
		all = append(all, l)
	}
	return all, nil
}

// state is the text of the environment's state after this command: what the job writes there stays, but for the
// number of the last order when a key is taken away. Whoever had that key can have used up every number, and the
// clock is higher than that of any order signed so far. A number just above the clock is one of those: it stays.
func (s server) state(l List, old *List) (string, error) {
	path := l.stateFolder() + "/state.json"
	raw, err := s.readOwn(path)
	if errors.Is(err, fs.ErrNotExist) {
		return `{"current":null,"last_number":0,"version":1}` + "\n", nil
	}
	if err != nil {
		return "", err
	}
	var facts map[string]json.RawMessage
	if err := json.Unmarshal(raw, &facts); err != nil {
		return "", fmt.Errorf("%s cannot be read: %w", path, err)
	}
	last, err := strconv.ParseInt(string(facts["last_number"]), 10, 64)
	if err != nil || last < 0 {
		return "", fmt.Errorf("%s does not say the number of the last order", path)
	}
	taken := old == nil
	if old != nil {
		taken = slices.ContainsFunc(old.Keys, func(k string) bool { return !slices.Contains(l.Keys, k) })
	}
	const hour = 60 * 60 * 1000
	if now := s.now().UnixMilli(); taken && (last < now || last > now+hour) {
		facts["last_number"] = json.RawMessage(strconv.FormatInt(now, 10))
		b, err := json.Marshal(facts)
		return string(b) + "\n", err
	}
	return string(raw), nil
}
