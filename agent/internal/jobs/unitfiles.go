package jobs

import (
	"cmp"
	"context"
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
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// This file asks who can write what systemd reads about a service. Each part of a setup makes systemd read all units
// again. A change that somebody else wrote would then count, "User=root" too, and the next restart would run his code as
// root.

// walk calls each for every folder, link and file on the way to path, also behind links, as the kernel goes. It ends
// where something is not there (fs.ErrNotExist).
func (s server) walk(path string, each func(at string, info os.FileInfo) error) error {
	at, left, links := "/", strings.Split(path, "/"), 0
	for {
		info, err := os.Lstat(s.at(at))
		if err != nil {
			return err
		}
		if err := each(at, info); err != nil {
			return err
		}
		if info.Mode()&fs.ModeSymlink != 0 {
			if links++; links > 40 {
				return fmt.Errorf("%s goes through too many links", shownFile(path))
			}
			target, err := os.Readlink(s.at(at))
			if err != nil {
				return err
			}
			if at = filepath.Dir(at); filepath.IsAbs(target) {
				at = "/"
			}
			left = append(strings.Split(target, "/"), left...)
		}
		for len(left) > 0 && (left[0] == "" || left[0] == ".") {
			left = left[1:]
		}
		if len(left) == 0 {
			return nil
		}
		at, left = filepath.Join(at, left[0]), left[1:] // at has no link in it, so ".." is what the kernel takes for it
	}
}

const devNull = "/dev/null" // systemd's word for "not this one"

// rootsAlone is an error when somebody other than root can change what is at path, or put something there.
func (s server) rootsAlone(path string) error {
	err := s.walk(path, func(at string, info os.FileInfo) error {
		if at == devNull || int(info.Sys().(*syscall.Stat_t).Uid) == s.uid && (info.Mode()&fs.ModeSymlink != 0 || info.Mode().Perm()&0o022 == 0) {
			return nil
		}
		return fmt.Errorf("somebody other than root can change %s, and systemd does as root what it says. Give %s to root alone (or the folder that it is in), run systemctl daemon-reload, and look again", shownFile(path), shownFile(at))
	})
	var unseen *fs.PathError
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return nil // all that is there is root's
	case errors.As(err, &unseen): // it names the file that it could not look at
		return fmt.Errorf("%s cannot be looked at", shownFile(path))
	}
	return err
}

// ofUnit are the files that systemd reads for a unit: its own, its drop-ins, and those with variables. For a pattern of
// these it names the folder too, where one can be added.
func (s server) ofUnit(p properties) (files, folders []string, err error) {
	files = append(files, p.one("FragmentPath"))
	files = append(files, strings.Fields(p.one("DropInPaths"))...)
	for _, line := range p["EnvironmentFiles"] {
		pattern, rest, _ := strings.Cut(line, " (ignore_errors=")
		if pattern == "" {
			continue
		}
		folders = append(folders, filepath.Dir(pattern))
		found, err := filepath.Glob(s.at(pattern))
		if err != nil || len(found) == 0 && !strings.HasPrefix(rest, "yes") {
			return nil, nil, fmt.Errorf("the EnvironmentFile %s cannot be read", pattern)
		}
		for _, f := range found {
			files = append(files, strings.TrimPrefix(f, s.root))
		}
	}
	slices.Sort(files)
	return slices.Compact(files), folders, nil
}

// unitIsRoots: the unit of this Odoo says what root wrote, and systemd has read all of it.
func (s server) unitIsRoots(ctx context.Context, unit string, p properties, who accountOf) error {
	files, folders, err := s.ofUnit(p)
	if err != nil {
		return err
	}
	for _, f := range slices.Concat(files, folders) {
		if err := s.rootsAlone(f); err != nil {
			return err
		}
	}
	text, err := s.systemctl(ctx, "show", "--property=UnitPath,UnitsLoadTimestampMonotonic")
	if err != nil {
		return err
	}
	places := unitPath.FindStringSubmatch(text)
	if places == nil {
		return errors.New("systemd does not say where its units are")
	}
	if err := s.allRead(unit, p, files, strings.Fields(places[1]), text); err != nil {
		return err
	}
	return s.writesNoUnit(ctx, strings.Fields(places[1]), who)
}

var (
	unitPath   = regexp.MustCompile(`(?m)^UnitPath=(.+)$`)
	unitsRead  = regexp.MustCompile(`(?m)^UnitsLoadTimestampMonotonic=([0-9]{1,18})$`)
	ownDropIns = regexp.MustCompile(`^# Made by "shiso-agent job allow"\.\n(\[Unit\]\nConditionPathExists=!(\S+)\n)?(\[Service\]\nEnvironment=PYTHONPATH=` + envDir + `/[0-9]+/current/python(?::(\S+))?\n)?$`)
)

// ours: the drop-in is one that this program writes for the unit. A setup that was cut off can have written it.
func (s server) ours(unit, path string) bool {
	text, err := s.readOwn(path)
	m := ownDropIns.FindStringSubmatch(string(text))
	return err == nil && path == dropInPath(unit) && m != nil && (m[2] == "" || m[2] == helper.ClosedMark("systemd:"+unit)) && (m[4] == "" || checkPythonPath(m[4]) == nil)
}

// allRead is an error when systemd would learn something from its next look at the unit's files that nobody has judged.
// It does not say so itself about a drop-in in a new folder.
func (s server) allRead(unit string, p properties, files, places []string, manager string) error {
	unread := func(path string) error {
		return fmt.Errorf("systemd has not read %s yet, and a setup would make it count. If you wrote it: systemctl daemon-reload. Then look again", path)
	}
	isRead := func(info os.FileInfo) bool { // two names can lead to one folder, as /lib and /usr/lib do
		return slices.ContainsFunc(files, func(f string) bool {
			other, err := os.Stat(s.at(f))
			return err == nil && os.SameFile(info, other)
		})
	}
	// The first unit file of the name counts.
	for _, place := range places {
		info, err := os.Stat(s.at(filepath.Join(place, unit)))
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return err
		}
		if !isRead(info) {
			return unread(filepath.Join(place, unit))
		}
		break
	}
	// Of drop-ins with one name the first counts too, in systemd's order: in each place those of the unit, then those of its
	// families from the closest on, and after all places those for every service.
	var folders []string
	for _, place := range places {
		folders = append(folders, filepath.Join(place, unit+".d"))
		name := strings.TrimSuffix(unit, ".service")
		for i := len(name) - 1; i >= 0; i-- {
			if name[i] == '-' {
				folders = append(folders, filepath.Join(place, name[:i+1]+".service.d"))
			}
		}
	}
	for _, place := range places {
		folders = append(folders, filepath.Join(place, "service.d"))
	}
	read, off := map[string]bool{}, map[string]string{} // by name: a read one came before, a switch-off did
	for _, folder := range folders {
		entries, err := os.ReadDir(s.at(folder))
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
		for _, e := range entries {
			path, name := filepath.Join(folder, e.Name()), e.Name()
			if path != dropInPath(unit) && name == filepath.Base(dropInPath(unit)) {
				return fmt.Errorf("%s has the name of the drop-in that SHISO writes, which would hide it: give it another name, run systemctl daemon-reload, and look again", path)
			}
			if !strings.HasSuffix(name, ".conf") || read[name] {
				continue
			}
			if target, _ := os.Readlink(s.at(path)); target == devNull {
				off[name] = cmp.Or(off[name], path)
				continue
			}
			info, err := os.Stat(s.at(path))
			switch {
			case err == nil && isRead(info) && off[name] != "":
				return unread(off[name])
			case err == nil && isRead(info):
				read[name] = true
			case off[name] == "" && !s.ours(unit, path):
				return unread(path)
			}
		}
	}
	if p.one("NeedDaemonReload") != "yes" {
		return nil
	}
	// Only our own drop-in may be newer. The kernel sets the time of a change (ctime), and no user can set it back.
	m := unitsRead.FindStringSubmatch(manager)
	var up unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &up); err != nil || m == nil || !s.ours(unit, dropInPath(unit)) {
		return unread("a change of " + unit)
	}
	at, _ := strconv.ParseInt(m[1], 10, 64) // at most 18 digits
	last := time.Now().Add(-time.Duration(up.Nano()) + time.Duration(at)*time.Microsecond)
	for _, f := range files {
		info, err := os.Stat(s.at(f))
		if err != nil {
			return err
		}
		changed := time.Unix(info.Sys().(*syscall.Stat_t).Ctim.Unix())
		if f != dropInPath(unit) && changed.After(last.Add(-time.Second)) { // a second for clocks that were set
			return unread(f)
		}
	}
	return nil
}

// groupsOf are the numbers of all groups that code of this user can have, under any name of his number: those of the
// user database, those that the unit of any of its services gives, with its drop-ins, by name or by number, and those
// that a process of his has now.
func (s server) groupsOf(ctx context.Context, who accountOf) ([]string, error) {
	var groups []string
	asked := map[string]bool{}
	database := func(name string) error {
		if asked[name] {
			return nil
		}
		asked[name] = true
		text, err := s.run(ctx, 0, "id", "-G", "--", name)
		groups = append(groups, strings.Fields(text)...)
		return err
	}
	if err := database(who.name); err != nil {
		return nil, err
	}
	names, err := s.everyService(ctx)
	if err != nil {
		return nil, err
	}
	all, err := s.units(ctx, names...)
	if err != nil {
		return nil, err
	}
	accounts := map[string]accountOf{who.name: who, who.uid: who}
	for _, p := range all {
		// Adds the groups of the processes that can be read.
		running, _ := s.running(p)
		for _, r := range running {
			if slices.Contains(r.uids, who.uid) {
				groups = append(groups, r.gids...)
			}
		}
		other := s.accountOfUnit(ctx, p, accounts)
		if other.uid != who.uid {
			continue
		}
		if err := database(other.name); err != nil {
			return nil, err
		}
		for _, group := range strings.Fields(p.one("SupplementaryGroups") + " " + p.one("Group")) {
			if n, err := strconv.Atoi(group); err == nil {
				group = strconv.Itoa(n) // systemd takes 050 for 50
			} else {
				line, err := s.run(ctx, 0, "getent", "group", "--", group)
				f := strings.Split(line, ":")
				if err != nil || len(f) < 3 {
					return nil, fmt.Errorf("there is no group %q, which %s names", group, p.one("Id"))
				}
				group = f[2]
			}
			groups = append(groups, group)
		}
	}
	return groups, nil
}

var errCanWrite = errors.New("this user can write it")

// writesNoUnit: this Odoo's user can write no unit of the server at all, of whatever type and whoever it belongs to, and
// none that is not started. Whether another user can is not asked: the yes for the server says so.
func (s server) writesNoUnit(ctx context.Context, places []string, who accountOf) error {
	groups, err := s.groupsOf(ctx, who)
	if err != nil {
		return err
	}
	can := func(path string) error {
		err := s.walk(path, func(at string, info os.FileInfo) error {
			st, mode := info.Sys().(*syscall.Stat_t), info.Mode()
			if at == devNull || mode&fs.ModeSymlink != 0 && strconv.Itoa(int(st.Uid)) != who.uid {
				return nil
			}
			group := mode.Perm()&0o020 != 0 && slices.Contains(groups, strconv.Itoa(int(st.Gid)))
			if mode.Perm()&0o020 != 0 && !group { // the rights of an access list show as those of the group
				size, err := unix.Lgetxattr(s.at(at), "system.posix_acl_access", nil)
				group = err == nil && size > 0
			}
			if strconv.Itoa(int(st.Uid)) == who.uid || group || mode.Perm()&0o002 != 0 {
				return errCanWrite
			}
			return nil
		})
		if errors.Is(err, errCanWrite) {
			return fmt.Errorf("the user %s can change %s, which systemd reads as root: give it to root alone, and look again", who.name, shownFile(path))
		}
		return nil // what is not there, or leads nowhere, is no unit
	}
	for _, place := range places {
		if err := can(place); err != nil {
			return err
		}
		entries, _ := os.ReadDir(s.at(place))
		for _, e := range entries {
			path := filepath.Join(place, e.Name())
			if err := can(path); err != nil {
				return err
			}
			if !strings.HasSuffix(path, ".d") {
				continue
			}
			drops, _ := os.ReadDir(s.at(path))
			for _, d := range drops {
				if err := can(filepath.Join(path, d.Name())); err != nil {
					return err
				}
			}
		}
	}
	return nil
}
