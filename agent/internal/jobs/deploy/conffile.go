package deploy

import (
	"bytes"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	// FingerprintFile lies beside the state, for root only; the command that allows deploys makes it.
	FingerprintFile = "fingerprint.key"
	savedFile       = "odoo.conf.was"
	maxConf         = 1 << 20
)

var (
	ErrBadFolder   = &release.Refusal{Code: "bad_folder", Msg: "a folder of the order cannot be in addons_path"}
	ErrConfChanged = &release.Refusal{Code: "conf_changed", Msg: "odoo.conf was changed since the plan: check again"}
	ErrConfClosed  = &release.Refusal{Code: "conf_not_checked", Msg: "nobody has looked whether this odoo.conf may be changed"}
)

// confFile is an odoo.conf that is open, with the folder it lies in. Both can belong to Odoo's user, who can put
// something else in their place at any moment: everything is done through the two handles, and place says whether they
// are still what the path leads to.
type confFile struct {
	server, path string
	folder       *os.Root
	file         *os.File
	seen         os.FileInfo // the file when it was read
	attributes   []string
	*odooConf
}

// half is the name of the new file until it is whole. It is a fixed one, so that a repair finds what a cut left.
func (c *confFile) half() string { return "." + path.Base(c.path) + ".shiso-new" }

func (c *confFile) Close() { errors.Join(c.file.Close(), c.folder.Close()) }

// openFolder walks to a folder without following a link.
func openFolder(server, folder string) (*os.Root, error) {
	at, err := os.OpenRoot(server)
	if err != nil {
		return nil, err
	}
	for _, name := range strings.FieldsFunc(folder, func(r rune) bool { return r == '/' }) {
		next, err := below(at, name)
		at.Close()
		if err != nil {
			return nil, confRefused("%s is not there, or %q on the way to it is a link: name the file itself in the service's -c", folder, name)
		}
		at = next
	}
	return at, nil
}

func below(at *os.Root, name string) (*os.Root, error) {
	info, err := at.Lstat(name)
	if err != nil {
		return nil, err
	}
	next, err := at.OpenRoot(name)
	if err != nil {
		return nil, err
	}
	if now, err := next.Stat("."); err != nil || !info.IsDir() || !os.SameFile(info, now) {
		return nil, errors.Join(errors.New("not a folder"), err, next.Close())
	}
	return next, nil
}

func openConf(server, at string) (*confFile, error) {
	if !path.IsAbs(at) || path.Clean(at) != at {
		return nil, confRefused("its path is not a full one")
	}
	folder, err := openFolder(server, path.Dir(at))
	if err != nil {
		return nil, err
	}
	file, info, raw, err := readWhole(folder, path.Base(at), maxConf)
	if err != nil {
		return nil, errors.Join(confRefused("%s is not a file of its own that stays as it is while it is read: no link, no second name, at most 1 MB", at), folder.Close())
	}
	c := &confFile{server: server, path: at, folder: folder, file: file, seen: info}
	if c.odooConf, err = parseConf(raw); err == nil {
		err = c.plain()
	}
	if err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}

// plain is an error when a new file could not have the same rights.
func (c *confFile) plain() (err error) {
	if mode := c.seen.Sys().(*syscall.Stat_t).Mode; mode&(unix.S_ISUID|unix.S_ISGID|unix.S_ISVTX) != 0 {
		return confRefused("it has the mode %o: take the rights away that only a program needs", mode&0o7777)
	}
	c.attributes, err = attributes(int(c.file.Fd()))
	for _, name := range c.attributes {
		if name != accessList && name != label && !strings.HasPrefix(name, "user.") {
			return confRefused("it has the attribute %.100q, which SHISO does not know", name)
		}
	}
	return err
}

// place is an error when the path no longer leads to the file that was read, or the file is not as it was then.
func (c *confFile) place() error {
	folder, err := openFolder(c.server, path.Dir(c.path))
	if err != nil {
		return errors.Join(ErrConfChanged, err)
	}
	defer folder.Close()
	here, err1 := c.folder.Stat(".")
	there, err2 := folder.Stat(".")
	info, err3 := folder.Lstat(path.Base(c.path))
	if errors.Join(err1, err2, err3) != nil || !os.SameFile(here, there) || !sameAs(c.seen, info) {
		return ErrConfChanged
	}
	return nil
}

// sameAs: the same file, and nobody wrote to it or changed its owner, rights or names since.
func sameAs(before, after os.FileInfo) bool {
	a, b := before.Sys().(*syscall.Stat_t), after.Sys().(*syscall.Stat_t)
	return os.SameFile(before, after) && after.Mode() == before.Mode() && a.Size == b.Size && a.Mtim == b.Mtim && a.Ctim == b.Ctim && a.Nlink == b.Nlink
}

// replace puts text in the place of the file in one step, as a file with the same owner and rights.
// shortcut: whoever writes to the file between the last look and the rename, some microseconds, loses what he wrote;
// Odoo is stopped then. renameat2 with RENAME_EXCHANGE could find that out.
func (c *confFile) replace(text []byte, at func()) error {
	if err := c.place(); err != nil {
		return err
	}
	if err := c.clean(); err != nil {
		return err
	}
	f, err := c.folder.OpenFile(c.half(), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return written(err)
	}
	at()
	_, err = f.Write(text)
	if err == nil {
		err = c.sameRights(f)
	}
	err = errors.Join(err, f.Sync(), f.Close())
	at()
	if err == nil {
		if err = c.place(); err == nil {
			err = c.folder.Rename(c.half(), path.Base(c.path))
		}
	}
	switch {
	case errors.Is(err, unix.EBUSY):
		return errors.Join(confRefused("%s is mounted alone, without its folder, so no new file can take its place", c.path), c.clean())
	case errors.Is(err, ErrConfChanged) || errors.Is(err, ErrConf):
		return errors.Join(err, c.clean())
	case err != nil:
		return errors.Join(written(err), c.clean())
	}
	at()
	return written(synced(c.folder))
}

// clean takes away what a run left that was cut off.
func (c *confFile) clean() error {
	if err := c.folder.Remove(c.half()); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return written(err)
	}
	return nil
}

// sameRights gives f the owner, mode, access list and label of the file. The owner comes last: until then f is root's.
func (c *confFile) sameRights(f *os.File) error {
	old, now := int(c.file.Fd()), int(f.Fd())
	given, err := attributes(now) // from the folder
	if err != nil {
		return err
	}
	for _, name := range given {
		if name == accessList {
			if err := unix.Fremovexattr(now, name); err != nil {
				return err
			}
		}
	}
	st := c.seen.Sys().(*syscall.Stat_t)
	for _, name := range c.attributes {
		want, err := attribute(old, name)
		if err != nil {
			return err
		}
		if has, err := attribute(now, name); err == nil && bytes.Equal(has, want) {
			continue
		}
		if err := unix.Fsetxattr(now, name, want, 0); err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
	}
	if err := unix.Fchmod(now, st.Mode&0o777); err != nil { // it leaves the access list as it is, whose mask it repeats
		return err
	}
	var is unix.Stat_t
	if err := unix.Fstat(now, &is); err != nil || is.Uid == st.Uid && is.Gid == st.Gid {
		return err
	}
	return unix.Fchown(now, int(st.Uid), int(st.Gid))
}

const (
	accessList = "system.posix_acl_access"
	label      = "security.selinux"
)

// attributes are the names of the extended attributes of an open file.
func attributes(fd int) ([]string, error) {
	b := make([]byte, 64<<10) // the most that Linux gives
	n, err := unix.Flistxattr(fd, b)
	if errors.Is(err, unix.ENOTSUP) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return strings.FieldsFunc(string(b[:n]), func(r rune) bool { return r == 0 }), nil
}

func attribute(fd int, name string) ([]byte, error) {
	b := make([]byte, 64<<10)
	n, err := unix.Fgetxattr(fd, name, b)
	return b[:max(n, 0)], err
}

// saved is what Restore needs to put the folders back. It lies beside the state while a change is unfinished, and holds
// nothing of the file but this one option and the comments between its lines.
type saved struct {
	Path    string   `json:"path"`
	Before  []string `json:"before"`
	After   []string `json:"after"`
	Was     string   `json:"was"`
	Now     string   `json:"now"`
	Version int      `json:"version"`
}

func (s saved) text() string {
	b, _ := json.Marshal(s) // strings and a number always marshal
	return string(b) + "\n"
}

// Addons is what a check says of the folders: those in the file that may be changed, and the mark of the whole file, by
// which an order names it. The mark goes through the journal. A plain hash there would let somebody who knows the
// rest of the file try passwords, so it needs a key that stays on this server.
func (e *Environment) Addons() (folders []string, mark string, err error) {
	c, err := e.openConf()
	if err != nil {
		return nil, "", err
	}
	defer c.Close()
	if folders, err = c.folders(); err != nil {
		return nil, "", err
	}
	mark, err = e.fingerprint(c.text)
	return folders, mark, err
}

func (e *Environment) openConf() (*confFile, error) {
	if e.Conf == "" {
		return nil, ErrConfClosed
	}
	c, err := openConf(e.Server, e.Conf)
	if err != nil {
		return nil, err
	}
	if err := e.sticky(c); err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}

// sticky is an error when only the owner of the file or of its folder can replace it, and neither is the job.
func (e *Environment) sticky(c *confFile) error {
	folder, err := c.folder.Stat(".")
	if err == nil && folder.Mode()&os.ModeSticky != 0 && int(folder.Sys().(*syscall.Stat_t).Uid) != e.UID {
		err = confRefused("its folder %s has the sticky bit (t) and is not root's, so the job cannot replace a file there: sudo chmod -t %s", path.Dir(c.path), path.Dir(c.path))
	}
	return err
}

var fingerprintKey = regexp.MustCompile(`^[0-9a-f]{64}\n$`)

// NewFingerprintKey is the text of a FingerprintFile.
func NewFingerprintKey() string {
	b := make([]byte, 32)
	rand.Read(b) // never an error
	return hex.EncodeToString(b) + "\n"
}

// IsFingerprintKey says whether NewFingerprintKey can have written this.
func IsFingerprintKey(text []byte) bool { return fingerprintKey.Match(text) }

func (e *Environment) fingerprint(text []byte) (string, error) {
	raw, err := e.Records.ReadFile(FingerprintFile)
	if err != nil || !IsFingerprintKey(raw) {
		return "", confRefused("%s is missing in the state folder of this environment: set up this environment again in SHISO", FingerprintFile)
	}
	h := hmac.New(sha256.New, raw)
	h.Write(text)
	return hex.EncodeToString(h.Sum(nil)), nil
}

// confChange is a change of the file that has passed every check and is not yet begun.
type confChange struct {
	*confFile
	text []byte
	saved
}

// changeOf looks at everything an order says of the folders; the release is the new one, which the link does not lead to
// yet. Nothing is returned when the file already says it.
func (e *Environment) changeOf(a *statement.AddonsPath, release string) (*confChange, error) {
	c, err := e.openConf()
	if err != nil {
		return nil, err
	}
	change, err := e.changeIn(c, a, release)
	if change == nil {
		c.Close()
	}
	return change, err
}

func (e *Environment) changeIn(c *confFile, a *statement.AddonsPath, release string) (*confChange, error) {
	mark, err := e.fingerprint(c.text)
	if err != nil {
		return nil, err
	}
	before, err := c.folders()
	if err != nil {
		return nil, err
	}
	if !hmac.Equal([]byte(mark), []byte(a.FileSHA256)) || !slices.Equal(before, a.Before) {
		return nil, ErrConfChanged
	}
	if err := e.mayName(before, a.After, release); err != nil {
		return nil, err
	}
	if slices.Equal(before, a.After) {
		return nil, nil
	}
	text, was, now, err := c.with(a.After)
	if err != nil {
		return nil, err
	}
	return &confChange{c, text, saved{Path: c.path, Before: before, After: a.After, Was: was, Now: now, Version: 1}}, nil
}

var plainFolder = regexp.MustCompile(`^(/[A-Za-z0-9_.+@-]+)+$`)

// mayName: every folder is one that the file names already, letter for letter, or lies in the release behind the link
// and holds a module. What lies in SHISO's own folders in another way is refused also when the file names it: a
// release by its own name stays when the next one is deployed. Odoo writes such a path when it saves its settings.
func (e *Environment) mayName(before, after []string, release string) error {
	refused := func(f, why string) error {
		return errors.Join(ErrBadFolder, fmt.Errorf("%.200q %s", f, why))
	}
	if len(after) == 0 {
		return ErrBadFolder
	}
	ours, all := e.Place+"/"+linkName+"/", path.Dir(e.Place)+"/"
	folder, err := e.Folder.OpenRoot("releases/" + release)
	if err != nil {
		return err
	}
	defer folder.Close()
	for i, f := range after {
		if !strings.HasPrefix(path.Clean(f)+"/", all) {
			if !slices.Contains(before, f) {
				return refused(f, "is neither in the file already nor a folder of this release")
			}
			continue
		}
		in, below := strings.CutPrefix(f, ours)
		switch {
		case !below || !plainFolder.MatchString(f) || path.Clean(f) != f:
			return refused(f, "is not a plain path below "+ours)
		case slices.Contains(after[:i], f):
			return refused(f, "is there twice")
		case !holdsModule(folder.FS(), in):
			return errors.Join(ErrBadFolder, MissingFolder(i+1))
		}
	}
	return nil
}

// MissingFolder is an add-ons folder below "current" that the new release does not have, or has without a module. It is
// named by its place in the list and never by its value, which can be anything of odoo.conf.
type MissingFolder int

func (n MissingFolder) Error() string {
	return fmt.Sprintf("add-ons folder %d is not a folder of the new release with a module in it", int(n))
}

// Holds is a MissingFolder for the first of these folders that lies below "current" and is not in this release.
func (e *Environment) Holds(release string, folders []string) error {
	in, err := e.Folder.OpenRoot("releases/" + release)
	if err != nil {
		return err
	}
	defer in.Close()
	current := e.Place + "/" + linkName
	for i, f := range folders {
		below, found := strings.CutPrefix(path.Clean(strings.TrimSpace(f))+"/", current+"/")
		if found && !holdsModule(in.FS(), path.Clean("./"+below)) {
			return MissingFolder(i + 1)
		}
	}
	return nil
}

// holdsModule: what Odoo takes for a folder of add-ons.
func holdsModule(in fs.FS, folder string) bool {
	if info, err := fs.Stat(in, folder); err != nil || !info.IsDir() {
		return false // nothing else is opened: a pipe would wait
	}
	f, err := in.Open(folder)
	if err != nil {
		return false
	}
	defer f.Close()
	dir, ok := f.(fs.ReadDirFile)
	for ok {
		entries, err := dir.ReadDir(256) // not all at once: the folder can be anybody's
		for _, e := range entries {
			if isFile(in, path.Join(folder, e.Name(), "__init__.py")) && isFile(in, path.Join(folder, e.Name(), "__manifest__.py")) {
				return true
			}
		}
		ok = err == nil
	}
	return false
}

func isFile(in fs.FS, name string) bool {
	info, err := fs.Stat(in, name)
	return err == nil && info.Mode().IsRegular()
}

// Ignored names the folders that Odoo passes over, because they are not there or hold no module. Of a pattern or a path
// with a variable only Odoo can say what it means.
func Ignored(server string, folders []string) (all []string) {
	for _, f := range folders {
		if strings.HasPrefix(f, "/") && !strings.ContainsAny(f, "$*?[") && !holdsModule(os.DirFS(server), strings.TrimPrefix(filepath.Clean(f), "/")) {
			all = append(all, f)
		}
	}
	return all
}

// keep writes down what a change will replace, before the state says that there is one.
func (e *Environment) keep(s saved) error {
	return written(e.writeRecord(savedFile, s.text()))
}

// asOdooSaves is the list as Odoo writes it when it saves its settings while this release runs: with the real path of
// each folder.
func (e *Environment) asOdooSaves(folders []string, r *releases.Record) (all []string) {
	for _, f := range folders {
		if in, ours := strings.CutPrefix(f, e.Place+"/"+linkName+"/"); ours && r != nil {
			f = e.Place + "/" + target(r) + "/" + in
		}
		all = append(all, f)
	}
	return all
}

// foldersBefore is odoo.conf, which the caller closes, and the text that puts back what it said before the change that
// the state names. Without the file as SHISO left it, only this one option is changed in the file that is there now, and
// only while it names the folders of before or after.
func (e *Environment) foldersBefore() (*confFile, []byte, error) {
	raw, err := e.Records.ReadFile(savedFile)
	var s saved
	if err != nil || json.Unmarshal(raw, &s) != nil || s.text() != string(raw) || s.Version != 1 {
		return nil, nil, errors.Join(confRefused("what stood in it before the change cannot be read"), err)
	}
	c, err := openConf(e.Server, s.Path)
	if err != nil {
		return nil, nil, err
	}
	text, err := c.back(s.Was, s.Now, s.Before, s.After, e.asOdooSaves(s.Before, e.State.Current), e.asOdooSaves(s.After, &e.State.Change.New))
	if err != nil {
		c.Close()
		return nil, nil, err
	}
	return c, text, nil
}

// foldersBack puts back what the file said before the change that the state names.
func (e *Environment) foldersBack() error {
	c, text, err := e.foldersBefore()
	if err != nil {
		return err
	}
	defer c.Close()
	if bytes.Equal(text, c.text) {
		c.clean() // a half file that stays has the rights of the file, and the next deploy looks for it before it begins
		return written(synced(c.folder))
	}
	if err = c.replace(text, e.at); errors.Is(err, fs.ErrPermission) {
		return errors.Join(e.sticky(c), err) // set since the deploy began, and what to do comes first
	}
	return err
}

// forget takes away what keep wrote, when nothing goes back any more.
func (e *Environment) forget() error {
	for _, name := range []string{savedFile, savedFile + halfEnd} {
		if err := e.Records.Remove(name); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return written(err)
		}
	}
	return nil
}
