package jobs

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
)

// An Odoo can find its own program through a PYTHONPATH that its administrator set. SHISO puts the packages of a release
// in front and keeps his value behind them, letter for letter. It writes only its own drop-in for that, never a file of
// his. So only a value counts of which it is certain what systemd makes of it, with folders that are no stranger's.

// The one line that is kept: nothing beside it, and the quotes around all of it.
var ownPythonPath = regexp.MustCompile(`^Environment\s*=\s*(?:PYTHONPATH=(\S+)|"PYTHONPATH=([^"]+)"|'PYTHONPATH=([^']+)')$`)

// pythonPath is what this Odoo gets.
func (l List) pythonPath() string {
	if l.PythonPath == "" {
		return l.python()
	}
	return l.python() + ":" + l.PythonPath
}

// pythonPathOf is the administrator's own value, "" without one. lines are those of the service's files but ours, and
// environ is what the process has: Odoo's user can rewrite that, so it can only make this an error.
func (s server) pythonPathOf(l List, p properties, lines []unitLine, environ string, who accountOf) (own string, err error) {
	unit, from := l.systemd(), ""
	for i, line := range lines {
		if !strings.Contains(line.text, "PYTHONPATH") {
			continue
		}
		dropin := slices.Contains(strings.Fields(p.one("DropInPaths")), line.file)
		m := ownPythonPath.FindStringSubmatch(line.text)
		switch {
		case m == nil || !dropin && line.file != p.one("FragmentPath") || i > 0 && lines[i-1].file == line.file && strings.HasSuffix(lines[i-1].text, `\`):
			return "", fmt.Errorf("%s sets PYTHONPATH in %s in a way that SHISO cannot keep: write it in the unit, alone on its line, as Environment=PYTHONPATH=/full/path", unit, line.file)
		case from != "":
			return "", fmt.Errorf("%s sets PYTHONPATH twice, in %s and in %s: leave one of them", unit, from, line.file)
		case dropin && filepath.Base(line.file) >= "shiso.conf": // systemd goes by the name alone, whatever the folder
			return "", fmt.Errorf("%s sets PYTHONPATH in %s, which systemd reads after SHISO's shiso.conf, so SHISO's own value would not count: give the file a name that comes before it", unit, line.file)
		}
		own, from = m[1]+m[2]+m[3], line.file
	}
	runs := ""
	for _, v := range strings.Split(environ, "\x00") {
		if v, ok := strings.CutPrefix(v, "PYTHONPATH="); ok {
			runs = v
		}
	}
	ours := runs == l.python() || strings.HasPrefix(runs, l.python()+":")
	if own == "" {
		if runs != "" && !ours {
			return "", fmt.Errorf("%s runs with a PYTHONPATH that its unit does not set: SHISO's own value would take its place", unit)
		}
		return "", nil
	}
	for _, line := range lines {
		k, v, _ := strings.Cut(line.text, "=")
		if strings.TrimSpace(k) == "Environment" && strings.TrimSpace(v) == "" || strings.ContainsAny(line.text, "\r\x00") {
			return "", fmt.Errorf("%s sets PYTHONPATH in %s, and %s has a line that can take it back (Environment= without a value, or a line break that only systemd sees): take that line away", unit, from, line.file)
		}
	}
	if runs != own && !ours {
		return "", fmt.Errorf("%s does not run with the PYTHONPATH that %s sets: restart it", unit, from)
	}
	if err = checkPythonPath(own); err == nil { // the folders are gone through up to /, so they have to be full paths
		err = s.ownFolders(own, who)
	}
	if err != nil {
		return "", fmt.Errorf("the PYTHONPATH of %s in %s: %w", unit, from, err)
	}
	return own, nil
}

// checkPythonPath: full paths, plain for systemd and for Python, and none of SHISO's. An empty entry would be the folder
// that Odoo is started in.
func checkPythonPath(value string) error {
	for _, f := range strings.Split(value, ":") {
		if err := checkPath("PYTHONPATH", f); err != nil {
			return err
		}
		if inside(f, "/opt/shiso") {
			return fmt.Errorf("PYTHONPATH %q is a folder of SHISO's", f)
		}
	}
	return nil
}

// ownFolders: nobody but root and the service's own user can put something in these folders, or another folder in their
// place. What lies in them is not looked at: a folder in one of them can be somebody else's.
func (s server) ownFolders(value string, who accountOf) error {
	_, err := within(readLimit, func() (_ struct{}, err error) {
		for _, f := range strings.Split(value, ":") {
			for at := f; ; at = filepath.Dir(at) {
				info, err := os.Lstat(s.at(at))
				if err != nil || !info.IsDir() {
					return struct{}{}, fmt.Errorf("%s is not there, or is a link or a file", at)
				}
				st, ok := info.Sys().(*syscall.Stat_t)
				if !ok || int(st.Uid) != s.uid && strconv.Itoa(int(st.Uid)) != who.uid || info.Mode().Perm()&0o022 != 0 {
					return struct{}{}, fmt.Errorf("somebody other than root and %s can write in %s", who.name, at)
				}
				if at == "/" {
					break
				}
			}
		}
		return struct{}{}, nil
	})
	return err
}

// pythonPathIn finds the variable in a line of a unit or of a file with variables, with the quotes that systemd knows.
var pythonPathIn = regexp.MustCompile(`"PYTHONPATH=([^"]*)|'PYTHONPATH=([^']*)|\bPYTHONPATH=(?:"([^"]*)|'([^']*)|([^\s"']*))`)

// loadsCodeOf says why code of this user can get into the Odoo of another service, "" when it cannot: a folder of its
// PYTHONPATH belongs to the user, or one on the way to it does.
func (s server) loadsCodeOf(who accountOf, p properties, running []process) string {
	unknown := func(why any) string {
		return fmt.Sprintf("is an Odoo, and nobody can say from where it loads Python code: %v", why)
	}
	var values []string
	seen, size := map[string]bool{}, 0
	add := func(value string) {
		if value != "" && !seen[value] {
			seen[value], size, values = true, size+len(value), append(values, value)
		}
	}
	for _, r := range running {
		environ, _, err := s.readSmall("/proc/"+r.pid+"/environ", 0)
		if ended(err) != nil {
			return unknown(err)
		}
		for _, v := range strings.Split(string(environ), "\x00") {
			if v, ok := strings.CutPrefix(v, "PYTHONPATH="); ok {
				add(v)
			}
		}
		if size > maxSmall { // of many processes, each with a value of its own
			return unknown("the PYTHONPATH of its processes is too large")
		}
	}
	runs := len(values) > 0
	lines, err := s.unitLines(p, "")
	if err != nil {
		return unknown(err)
	}
	for _, line := range lines {
		for _, m := range pythonPathIn.FindAllStringSubmatch(line.text, -1) {
			value := strings.Join(m[1:], "")
			if runs && !fullPaths(value) {
				continue // the running one says what it means
			}
			add(value)
		}
	}
	at, err := within(readLimit, func() (string, error) {
		for _, value := range values {
			if !fullPaths(value) {
				return "", errors.New("its PYTHONPATH is not a list of full paths")
			}
			for _, f := range strings.Split(value, ":") {
				if at, err := s.belongsTo(who, f); at != "" || err != nil {
					return at, err
				}
			}
		}
		return "", nil
	})
	switch {
	case err != nil: // the error can name a folder that the process chose
		return unknown("its PYTHONPATH is not a list of full paths, or a folder of it cannot be looked at")
	case at != "":
		if checkPath("PYTHONPATH", at) != nil {
			at = "a folder with an odd name"
		}
		return fmt.Sprintf("loads Python code from %s (PYTHONPATH), which belongs to %s", at, who.name)
	}
	return ""
}

// fullPaths: a list that says by itself which folders it means.
func fullPaths(value string) bool {
	return !strings.ContainsAny(value, `%$\`) && !slices.ContainsFunc(strings.Split(value, ":"), func(f string) bool { return !filepath.IsAbs(f) })
}

// belongsTo gives the first folder of this user among f, those above it, and those that links on the way lead to.
func (s server) belongsTo(who accountOf, f string) (string, error) {
	all := []string{f}
	for i := 0; i < len(all); i++ {
		if i == 40 { // where Linux gives up too
			return "", fmt.Errorf("%s has too many links", f)
		}
		for at := filepath.Clean(all[i]); ; at = filepath.Dir(at) {
			info, err := os.Lstat(s.at(at))
			if err != nil && !errors.Is(err, fs.ErrNotExist) {
				return "", err
			}
			if err == nil {
				if strconv.Itoa(int(info.Sys().(*syscall.Stat_t).Uid)) == who.uid {
					return at, nil
				}
				if to, err := os.Readlink(s.at(at)); err == nil {
					if !filepath.IsAbs(to) {
						to = filepath.Join(filepath.Dir(at), to)
					}
					all = append(all, to)
				}
			}
			if at == "/" {
				break
			}
		}
	}
	return "", nil
}
