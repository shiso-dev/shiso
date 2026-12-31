package place

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"os"
	"path"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	recordFile = fetch.RecordFile
	maxPath    = 4096 // as Linux has it, with the byte at its end
	batch      = 256  // names of a folder that are read at once
	mostHops   = 40   // links that one link may lead through, as Linux has it

	// Nobody writes a release. Its files are open to read, and the environment's folder above them says to whom: root and
	// the group of the Odoo service, which runs from it.
	folderMode, fileMode, programMode = 0o555, 0o444, 0o555
	// Add-ons lie at most two folders below code/: code/OCA/server-tools/<module>. The agent's scan reads no deeper.
	moduleDepth = 3
	// roomEvery is how much of one file is written before the reserve is looked at again.
	roomEvery = 64 << 20
)

var manifests = []string{"__manifest__.py", "__openerp__.py"}

// copier copies the files of one version into an empty folder of this job's.
type copier struct {
	j       Job
	ctx     context.Context
	uid     int // of the fetch job's user
	all     *os.Root
	left    int64 // bytes that the release may still take
	kept    int   // bytes of the paths and targets of the links
	links   map[string]string
	modules map[string]bool
}

// make writes the release under a name that is none, and gives it its name when all of it is on the disk.
func (j Job) make(ctx context.Context, r Request, source *os.Root, uid int, all *os.Root) error {
	for _, dir := range []string{placing, placing + "/code", placing + "/python"} {
		if err := all.Mkdir(dir, 0o700); err != nil {
			return err
		}
	}
	out, err := all.OpenRoot(placing + "/code")
	if err != nil {
		return err
	}
	defer out.Close()
	most := int64(releases.MostBytes)
	if j.most != 0 {
		most = j.most
	}
	c := &copier{j: j, ctx: ctx, uid: uid, all: all, left: most, links: map[string]string{}, modules: map[string]bool{}}
	if err := c.folder(source, out, ""); err != nil {
		return err
	}
	if err := c.tooDeep(); err != nil {
		return err
	}
	if err := c.writeLinks(out); err != nil { // last, so that no file is written through one
		return err
	}
	// Nobody writes in a release: the right to write goes from every folder.
	j.at("close")
	if err := modes(ctx, all, placing+"/code", folderMode); err != nil {
		return err
	}
	j.at("count")
	if err := j.count(r, out); err != nil {
		return err
	}
	return j.finish(ctx, r, all)
}

// count calculates the content number over the copy, which nobody but root can change: what the fetch user did while
// it was made shows here.
func (j Job) count(r Request, out *os.Root) error {
	files, err := releases.Read(out, j.UID)
	if err != nil {
		return &refusal{word: badTree}
	}
	number, err := statement.ContentNumber(files)
	if err != nil || number != r.ContentNumber {
		return refuse(contentNumber)
	}
	return nil
}

// finish writes the record, closes the folders and gives the release its name in one step.
func (j Job) finish(ctx context.Context, r Request, all *os.Root) error {
	record := releases.Record{Version: 1, Name: r.Release, Commit: r.Commit, ContentNumber: r.ContentNumber, Packages: []statement.Package{}}
	f, err := all.OpenFile(placing+"/release.json", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return err
	}
	_, err = f.WriteString(record.Text())
	if err := errors.Join(err, f.Chmod(0o600), f.Close()); err != nil {
		return err
	}
	for _, dir := range []string{placing + "/python", placing} {
		if err := all.Chmod(dir, folderMode); err != nil {
			return err
		}
	}
	folder, err := all.Open(".")
	if err != nil {
		return err
	}
	defer folder.Close()
	// The files first, then the name: after a power cut a release that has its name has its files too.
	if err := unix.Syncfs(int(folder.Fd())); err != nil {
		return err
	}
	j.at("finish")
	if err := context.Cause(ctx); err != nil {
		return err // the last look: a release that has its name stays
	}
	j.at("rename")
	if err := all.Rename(placing, r.Release); err != nil {
		return err
	}
	return folder.Sync()
}

// folder copies what lies in one folder of the source into out. No link is followed, and everything has to be the fetch
// user's. Every step is taken from the folder that is open, never from the top again, so depth costs no time. A level
// holds three descriptors, and maxPath bounds the levels.
func (c *copier) folder(source, out *os.Root, at string) error {
	f, err := source.Open(".")
	if err != nil {
		return refuse(badTree)
	}
	defer f.Close()
	empty := true
	for {
		entries, err := f.ReadDir(batch)
		for _, e := range entries {
			empty = false
			if err := context.Cause(c.ctx); err != nil {
				return err
			}
			if err := c.entry(source, out, at, e.Name()); err != nil {
				return err
			}
		}
		if err == io.EOF {
			break
		}
		if err != nil {
			return refuse(badTree)
		}
	}
	if empty {
		return &refusal{badTree, at}
	}
	return nil
}

func (c *copier) entry(source, out *os.Root, at, name string) error {
	full := path.Join(at, name)
	bad := &refusal{badTree, at}
	if strings.EqualFold(name, ".git") || len(full) >= maxPath {
		return bad
	}
	info, err := source.Lstat(name)
	if err != nil {
		return bad
	}
	if c.left -= releases.Block; c.left < 0 {
		return refuse(versionSize)
	}
	if slices.Contains(manifests, name) {
		if _, err := source.Lstat("__init__.py"); err == nil {
			c.modules[at] = true
		}
	}
	switch info.Mode().Type() {
	case os.ModeDir:
		return c.below(source, out, name, full)
	case os.ModeSymlink:
		target, err := source.Readlink(name)
		if err != nil || target == "" || len(target) >= maxPath || !releases.Owned(info, c.uid) {
			return bad
		}
		c.links[full], c.kept = target, c.kept+len(full)+len(target)
		if len(c.links) > releases.MostLinks {
			return refuse(tooManyLinks)
		}
		if c.kept > releases.MostKept {
			return refuse(linksTooLong)
		}
		return nil
	case 0:
		return c.file(source, out, name, full, info)
	}
	return bad
}

func (c *copier) below(source, out *os.Root, name, full string) error {
	sub, err := releases.Below(source, name, c.uid)
	if err != nil {
		return &refusal{badTree, full}
	}
	defer sub.Close()
	if err := out.Mkdir(name, 0o700); err != nil {
		return err
	}
	below, err := out.OpenRoot(name)
	if err != nil {
		return err
	}
	defer below.Close()
	return c.folder(sub, below, full)
}

// file copies one file through the handle that was looked at. Its size is what was read, not what was said of it: the
// file can grow meanwhile. A file with a second name is refused: it could be anybody's file on this disk.
func (c *copier) file(source, out *os.Root, name, full string, info fs.FileInfo) error {
	in, err := releases.Open(source, name, info, c.uid)
	if err != nil {
		return &refusal{badTree, full}
	}
	defer in.Close()
	if info.Size() > c.left+releases.Block { // the entry has taken one block already
		return refuse(versionSize)
	}
	if err := c.j.room(c.all, info.Size()); err != nil {
		return err
	}
	c.j.at("copy " + full)
	mode := os.FileMode(fileMode)
	if info.Mode()&0o100 != 0 {
		mode = programMode
	}
	to, err := out.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, 0o600)
	if err != nil {
		return err
	}
	// Only the size that the reserve was looked at for: a file that grows meanwhile is refused.
	var n int64
	for err == nil && n <= info.Size() {
		var step int64
		step, err = io.CopyN(to, in, min(roomEvery, info.Size()+1-n))
		if n += step; err == nil {
			err = c.j.room(c.all, 0)
		}
	}
	if errors.Is(err, io.EOF) {
		err = nil
	}
	if err := errors.Join(err, to.Chmod(mode), to.Close()); err != nil {
		return err
	}
	if c.left -= max(0, (n+releases.Block-1)/releases.Block-1) * releases.Block; c.left < 0 {
		return refuse(versionSize)
	}
	if n != info.Size() {
		return &refusal{badTree, full}
	}
	return c.j.room(c.all, 0)
}

// tooDeep refuses a module that the agent's scan would not see. What lies inside a module is part of it.
func (c *copier) tooDeep() error {
	seen := map[string]bool{}
	for folder := range c.modules {
		if err := context.Cause(c.ctx); err != nil {
			return err
		}
		if folder == "" || strings.Count(folder, "/") < moduleDepth || c.covered(parent(folder), seen) {
			continue
		}
		return &refusal{moduleTooDeep, folder}
	}
	return nil
}

// covered says whether a folder is a module or lies in one. Each folder is answered once and remembered in seen: many
// modules can lie below the same thousands of folders.
func (c *copier) covered(folder string, seen map[string]bool) bool {
	in, known := seen[folder]
	if !known {
		in = c.modules[folder] || folder != "" && c.covered(parent(folder), seen)
		seen[folder] = in
	}
	return in
}

// parent is the folder above a folder of the version, "" for the version itself.
func parent(folder string) string {
	if folder = path.Dir(folder); folder == "." {
		return ""
	}
	return folder
}

// writeLinks makes the links by their whole paths: how long those may be together bounds what that costs.
func (c *copier) writeLinks(out *os.Root) error {
	if err := checkLinks(c.links); err != nil {
		return err
	}
	c.j.at("links")
	for name, target := range c.links {
		if err := context.Cause(c.ctx); err != nil {
			return err
		}
		if err := out.Symlink(target, name); err != nil {
			return err
		}
	}
	return nil
}

// mostSteps bounds what the check of all links of a version may cost together: a few links can lead through each other
// so that each one costs seconds. 10,000 links of ten folders each cost a tenth of it.
const mostSteps = 10_000_000

var errTangled = &refusal{word: linksTooTangled}

// checkLinks refuses a link that leads out of the version, and links that cost too much to follow.
func checkLinks(links map[string]string) error {
	steps := mostSteps
	for _, name := range slices.Sorted(maps.Keys(links)) {
		if !inside(links, name, &steps) {
			if steps < 0 {
				return errTangled
			}
			return &refusal{badLink, name}
		}
	}
	return nil
}

// inside says whether a link leads to a place in the version, also through other links: "a/b/.." is not "a" when b is
// a link. So each part is followed as the kernel follows it. A loop is refused. Each part takes from steps as much as
// the folders that lie above it, and there is no more to do when nothing is left.
func inside(links map[string]string, name string, steps *int) bool {
	var at []string // the folders that are gone into, none of them a link
	if dir := path.Dir(name); dir != "." {
		at = strings.Split(dir, "/")
	}
	todo, hops := []string{path.Base(name)}, 0
	for len(todo) > 0 {
		if *steps -= 1 + len(at); *steps < 0 {
			return false
		}
		part := todo[0]
		todo = todo[1:]
		switch part {
		case "", ".":
		case "..":
			if len(at) == 0 {
				return false
			}
			at = at[:len(at)-1]
		default:
			at = append(at, part)
			target, link := links[strings.Join(at, "/")]
			if !link {
				continue
			}
			if hops++; hops > mostHops || strings.HasPrefix(target, "/") {
				return false
			}
			at, todo = at[:len(at)-1], append(strings.Split(target, "/"), todo...)
		}
	}
	return true
}

// remove deletes a folder of this job's. Root here has no right to write where the mode gives none, so it gives itself
// that right first.
func remove(dir *os.Root, name string) error {
	info, err := dir.Lstat(name)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if info.IsDir() {
		if err := modes(context.Background(), dir, name, 0o700); err != nil { // also when the run is stopped
			return err
		}
	}
	return dir.RemoveAll(name)
}

// modes gives a folder and every folder below it a mode, each from the folder that holds it. Root here goes on in a
// folder without the right to write.
func modes(ctx context.Context, dir *os.Root, name string, mode os.FileMode) error {
	return folders(ctx, dir, name, name, func(dir *os.Root, name string) error { return dir.Chmod(name, mode) })
}

// folders visits a folder and every folder below it, the upper one first. It goes into no mounted one, and says where
// that is: at is the name of the folder for the journal.
func folders(ctx context.Context, dir *os.Root, name, at string, visit func(dir *os.Root, name string) error) error {
	if err := context.Cause(ctx); err != nil {
		return err
	}
	// What is mounted here is not this job's to change, and RemoveAll would empty it.
	if err := sameMount(dir, name); err != nil {
		return fmt.Errorf("%s: %w", at, err)
	}
	if err := visit(dir, name); err != nil {
		return err
	}
	sub, err := dir.OpenRoot(name)
	if err != nil {
		return err
	}
	defer sub.Close()
	entries, err := list(sub)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if e.IsDir() {
			if err := folders(ctx, sub, e.Name(), at+"/"+e.Name(), visit); err != nil {
				return err
			}
		}
	}
	return nil
}

// sameMount is an error when a folder is mounted there. A folder of the same file system can be mounted too, and its
// device then says nothing; only a kernel before 5.8 does not know the mount.
func sameMount(dir *os.Root, name string) error {
	held, err := dir.Open(".")
	if err != nil {
		return err
	}
	defer held.Close()
	var of [2]unix.Statx_t
	for i, one := range []string{"", name} {
		if err := unix.Statx(int(held.Fd()), one, unix.AT_EMPTY_PATH|unix.AT_SYMLINK_NOFOLLOW, unix.STATX_MNT_ID, &of[i]); err != nil {
			return &fs.PathError{Op: "statx", Path: name, Err: err}
		}
		if of[i].Mask&unix.STATX_MNT_ID == 0 {
			return &fs.PathError{Op: "statx", Path: name, Err: errors.New("this kernel does not say what is mounted: Linux 5.8 or newer is needed")}
		}
	}
	if of[0].Mnt_id != of[1].Mnt_id || of[0].Dev_major != of[1].Dev_major || of[0].Dev_minor != of[1].Dev_minor {
		return refuse(cannotWrite)
	}
	return nil
}

func list(dir *os.Root) ([]os.DirEntry, error) {
	f, err := dir.Open(".")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return f.ReadDir(-1)
}

// shown makes a name from a repository safe to print, and short.
func shown(name string) string {
	name = strings.Map(func(r rune) rune {
		if !unicode.IsPrint(r) || r == utf8.RuneError {
			return '?'
		}
		return r
	}, name)
	for len(name) > 150 { // bytes, as for the fetch job
		_, size := utf8.DecodeLastRuneInString(name)
		name = name[:len(name)-size]
	}
	return name
}
