package jobs

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// This file decides whether SHISO may change addons_path in the odoo.conf of a service. What it writes there must be
// what this Odoo then uses, and no other service may read the same file.

// sharedFolders hold the files of many programs. The deploy job gets the folder of odoo.conf to write in, because a file
// is replaced by a new one beside it; it never gets one of these.
var sharedFolders = []string{"/", "/etc", "/opt", "/srv", "/home", "/var", "/var/lib", "/mnt", "/media", "/tmp", "/var/tmp"}

// maxBeside is how many files are looked at beside an odoo.conf.
const maxBeside = 200

// confFolder is what the deploy job may write in for the odoo.conf, and an error when that would be too much.
func (s server) confFolder(l List) (string, error) {
	folder := filepath.Dir(l.Conf)
	refused := func(why string) (string, error) {
		return "", fmt.Errorf("%s %s: move it to a folder of its own, for example /etc/odoo, name it in the service's -c and set up this environment again in SHISO", l.Conf, why)
	}
	if slices.Contains(sharedFolders, folder) {
		return refused("lies in a folder that many programs share, where SHISO's job cannot write")
	}
	if err := s.parents(folder); err != nil { // systemd follows a link on the way, and gives the job what it leads to
		return refused(fmt.Sprintf("lies where SHISO's job cannot be kept to one folder, because %v", err))
	}
	if strings.HasPrefix(folder, "/etc/") {
		if other := s.besideConf(folder); other != "" {
			return refused("lies in a folder with settings of other programs, where SHISO's job cannot write (" + other + ")")
		}
	}
	return folder, nil
}

// besideConf names something in the folder that is no odoo.conf, "" when there is nothing else.
func (s server) besideConf(folder string) string {
	at, err := os.Open(s.at(folder))
	if err != nil {
		return folder + " cannot be read"
	}
	defer at.Close()
	entries, err := at.ReadDir(maxBeside + 1) // no more: Odoo's user can own the folder and fill it
	if err != nil && !errors.Is(err, io.EOF) {
		return folder + " cannot be read"
	}
	if len(entries) > maxBeside {
		return fmt.Sprintf("it has more than %d entries", maxBeside)
	}
	for _, e := range entries {
		at := folder + "/" + e.Name()
		if strings.HasPrefix(e.Name(), ".") && strings.HasSuffix(e.Name(), ".shiso-new") {
			continue // of a run of ours that was cut off
		}
		if text, _, err := s.readSmall(at, unix.O_NOFOLLOW); err != nil || !isOdooConf(text) {
			if checkPath("a file", at) != nil { // Odoo's user can own the folder and chooses the names
				return "a file with an odd name in " + folder
			}
			return at
		}
	}
	return ""
}

// addons adds to the answer of a check what it says of the folders. That they cannot be changed is a reason of its own:
// a deploy that leaves them alone is still possible.
func (s server) addons(ctx context.Context, l, now List, e *deploy.Environment, limit time.Duration, r deploy.Result) {
	type answer struct {
		folders, ignored []string
		mark             string
	}
	a, err := within(limit, func() (a answer, err error) {
		if l.Conf != now.Conf {
			return a, fmt.Errorf("the service uses another odoo.conf (%s) than its administrator allowed: set up this environment again in SHISO", now.Conf)
		}
		if err := s.mayChangeConf(ctx, l); err != nil {
			return a, err
		}
		e.Conf = l.Conf
		if a.folders, a.mark, err = e.Addons(); err == nil {
			a.ignored = deploy.Ignored(s.at("/"), a.folders)
		}
		return a, err
	})
	if errors.Is(err, errNoAnswer) {
		err = errors.New("there was not enough time to look at the add-ons folders: the server is slow, or a disk does not answer. Check again")
	}
	if err != nil {
		r["addons_path_reason"] = []string{said(err)}
		return
	}
	r["addons_path"], r["addons_path_ignored"], r["odoo_conf_fingerprint"] = a.folders, a.ignored, []string{a.mark}
}

// Odoo takes the folders from here before it looks into odoo.conf, from version 19 on.
var (
	foldersVariable  = regexp.MustCompile(`\bODOO_ADDONS_PATH\b`)
	foldersInEnviron = regexp.MustCompile(`(?:^|\x00)ODOO_ADDONS_PATH=`)
	confVariable     = regexp.MustCompile(`\b(?:ODOO_RC|OPENERP_SERVER)=([^\s"'\x00]+)`)
)

// mayChangeConf is an error when the add-ons folders in the odoo.conf of the list are not what its service uses, or not
// for it alone. A run asks it before it changes them, as every check does.
func (s server) mayChangeConf(ctx context.Context, l List) error {
	folder, err := s.confFolder(l)
	if err != nil {
		return err
	}
	if unit, err := s.readOwn(unitDir + "/" + l.unitName() + ".service"); err != nil || !strings.Contains(string(unit), "\nReadWritePaths=-"+folder+"\n") {
		return fmt.Errorf("SHISO's job may not write in %s yet: set up this environment again in SHISO", folder)
	}
	names, err := s.everyService(ctx)
	if err != nil {
		return err
	}
	all, err := s.units(ctx, append([]string{l.systemd()}, names...)...)
	if err != nil {
		return err
	}
	for _, p := range all {
		unit := p.one("Id")
		running, err := s.running(p)
		if err != nil {
			return fmt.Errorf("nobody can say which odoo.conf %s uses: %w", unit, err)
		}
		lines := startLines(p)
		for _, r := range running {
			lines = append(lines, r.argv)
		}
		if unit == l.systemd() {
			err = s.foldersElsewhere(p, lines, running)
		} else {
			err = s.readsConf(l.Conf, p, lines, running)
		}
		if err != nil {
			return err
		}
	}
	return nil
}

// foldersElsewhere is an error when the service says its folders in another place than odoo.conf.
func (s server) foldersElsewhere(p properties, lines [][]string, running []process) error {
	unit := p.one("Id")
	for _, argv := range lines {
		if len(longOption(argv, "--addons-path")) > 0 {
			return fmt.Errorf("the add-ons folders are set in the start command of %s: move them to addons_path in odoo.conf, then check again", unit)
		}
	}
	return s.foldersInVariable(p, running)
}

// variableSetsFolders is foldersInVariable for the service of the list.
func (s server) variableSetsFolders(ctx context.Context, l List) error {
	units, err := s.units(ctx, l.systemd())
	if err != nil {
		return err
	}
	running, err := s.running(units[0])
	if err != nil {
		return err
	}
	return s.foldersInVariable(units[0], running)
}

// foldersInVariable is an error when the service says its folders in ODOO_ADDONS_PATH, which counts over odoo.conf.
func (s server) foldersInVariable(p properties, running []process) error {
	unit := p.one("Id")
	variable := func(where string) error {
		return fmt.Errorf("the add-ons folders are set by the variable ODOO_ADDONS_PATH in %s: move them to addons_path in odoo.conf, then check again", where)
	}
	texts, err := s.unitLines(p, "")
	if err != nil {
		return err
	}
	for _, line := range texts {
		if foldersVariable.MatchString(line.text) {
			return variable(line.file)
		}
	}
	for _, r := range running {
		environ, _, err := s.readSmall("/proc/"+r.pid+"/environ", 0)
		if ended(err) != nil {
			return err
		}
		if foldersInEnviron.Match(environ) {
			return variable("the running " + unit)
		}
	}
	return nil
}

// readsConf is an error when a service is started with this odoo.conf, under any name of it, or is an Odoo of which
// nobody can say that. An Odoo without the option finds its file through a variable.
func (s server) readsConf(conf string, p properties, lines [][]string, running []process) error {
	unknown := fmt.Errorf("nobody can say which odoo.conf %s uses: name it there with its full path (-c /full/path/odoo.conf), then check again", p.one("Id"))
	var files []string
	odoo := false
	ours := func(f string) bool { return filepath.Base(f) == filepath.Base(conf) } // from the folder it is started in
	for _, argv := range lines {
		is := startsOdoo(argv) || anyOdoo.MatchString(strings.Join(argv, " "))
		odoo = odoo || is
		for _, f := range append(longOption(argv, "--config"), configPath(argv)) {
			if is || filepath.IsAbs(f) || ours(f) { // OpenVPN has such an option too, with a name in a folder of its own
				files = append(files, f)
			}
		}
		if named := option(argv, "-c", "--config"); named != "" && !filepath.IsAbs(named) && (startsOdoo(argv) || ours(named)) {
			return unknown
		}
	}
	if odoo {
		texts, err := s.unitLines(p, "")
		if err != nil {
			return unknown
		}
		for _, line := range texts {
			for _, m := range confVariable.FindAllStringSubmatch(line.text, -1) {
				files = append(files, m[1])
			}
		}
		for _, r := range running {
			environ, _, err := s.readSmall("/proc/"+r.pid+"/environ", 0)
			if ended(err) != nil {
				return unknown
			}
			for _, v := range strings.Split(string(environ), "\x00") {
				if m := confVariable.FindStringSubmatch(v); m != nil {
					files = append(files, m[1])
				}
			}
		}
	}
	info, err := os.Stat(s.at(conf))
	for _, f := range files {
		if f == "" {
			continue
		}
		if !filepath.IsAbs(f) {
			return unknown
		}
		if other, gone := os.Stat(s.at(f)); f == conf || err == nil && gone == nil && os.SameFile(info, other) {
			return fmt.Errorf("%s uses the same odoo.conf (%s): give each service a file of its own, then check again", p.one("Id"), conf)
		}
	}
	return nil
}

// longOption are the values of an option in every spelling that Odoo's parser takes: it completes a shorter one.
func longOption(argv []string, long string) (values []string) {
	for i, a := range argv {
		name, value, together := strings.Cut(a, "=")
		if len(name) < 3 || !strings.HasPrefix(long, name) {
			continue
		}
		if !together && i+1 < len(argv) {
			value = argv[i+1]
		}
		values = append(values, value)
	}
	return values
}
