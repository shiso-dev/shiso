package fetch

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/releases"
)

const (
	mostVersion = releases.MostBytes // bytes of the files of one version

	block      = releases.Block
	maxPath    = 4096    // as Linux has it, with the byte at its end
	maxPart    = 255     // bytes of one name in a path
	maxModules = 1 << 20 // bytes of .gitmodules
	modules    = ".gitmodules"

	// What a commit may have many of. The names and link targets lie in memory, and each entry is a file on the disk.
	mostSubmodules = 200      // of one repository, as SHISO reads them
	mostFiles      = 150_000  // files, programs and links of a version, as SHISO numbers them
	maxListed      = 64 << 20 // bytes of the lists of all repositories of a version
	entryBytes     = 64       // what an entry takes in a list beside its name
	mostLinks      = releases.MostLinks
	maxKept        = releases.MostKept

	unclear = "?" // the address of a submodule that .gitmodules says in two ways; it means no place
)

// entry is one file, program, link, submodule or folder of a commit.
type entry struct {
	mode, object string
	size         int64
	path         string
}

const (
	modeFile, modeProgram, modeLink, modeModule, modeFolder = "100644", "100755", "120000", "160000", "040000"
)

// room is what the files of one version may still take, and what they have taken of the counted things.
type room struct {
	left                int64
	listed, links, kept int
	files               int
	under               string // the submodule's folder with its "/", "" for the main repository
}

func (r *room) take(e entry, last string) error {
	long := len(r.under) + len(e.path)
	r.listed += long + entryBytes
	if e.mode != modeModule {
		r.files++
	}
	if e.mode == modeLink {
		r.links, r.kept = r.links+1, r.kept+long+int(min(e.size, maxPath))
	}
	switch {
	case r.listed > maxListed, r.files > mostFiles:
		return fail(tooManyFiles)
	case r.links > mostLinks:
		return fail(tooManyLinks)
	case r.kept > maxKept:
		return fail(linksTooLong)
	}
	if e.mode == modeFolder { // on the disk it counts with the first file in it
		return nil
	}
	r.left -= (e.size + block - 1) / block * block
	if e.size == 0 {
		r.left -= block
	}
	// the folders that this path needs and the one before it did not have
	folders, before := strings.Split(e.path, "/"), strings.Split(last, "/")
	for i := range len(folders) - 1 {
		if i >= len(before)-1 || folders[i] != before[i] {
			r.left -= int64(len(folders)-1-i) * block
			break
		}
	}
	if r.left < 0 {
		return fail(versionTooLarge)
	}
	return nil
}

// list reads the whole tree of a commit, and refuses a name that could leave its folder. Git checks these names too when
// it fetches, and this does not rely on it. It stops at the limit: a few small trees can name billions of files.
func (g *git) list(ctx context.Context, commit string, r *room) (entries []entry, err error) {
	err = g.run(ctx, nil, func(out io.Reader) error {
		lines, submodules, last := bufio.NewReaderSize(out, maxPath+200), 0, ""
		for {
			text, err := lines.ReadSlice(0)
			if err == io.EOF && len(text) == 0 {
				return nil
			}
			if err != nil {
				return fail(badTree)
			}
			e, good := parseEntry(string(text[:len(text)-1]))
			if !good || !cleanPath(e.path) || len(r.under)+len(e.path) >= maxPath {
				return &Failure{Word: badTree, Folder: folderOf(e)}
			}
			if e.mode == modeModule {
				if submodules++; submodules > mostSubmodules {
					return fail(tooManySubmodules)
				}
			}
			if err := r.take(e, last); err != nil {
				return err
			}
			if e.mode != modeFolder { // no file is written for one, but Git walks it, so it is listed and counted
				entries, last = append(entries, e), e.path
			}
		}
	}, "ls-tree", "-r", "-t", "-z", "-l", "--full-tree", commit)
	return entries, err
}

// folderOf: only a submodule is named.
func folderOf(e entry) string {
	if e.mode == modeModule {
		return e.path
	}
	return ""
}

func parseEntry(text string) (e entry, good bool) {
	head, name, found := strings.Cut(text, "\t")
	f := strings.Fields(head) // mode, type, object, size
	if !found || len(f) != 4 || !commitRe.MatchString(f[2]) {
		return e, false
	}
	e = entry{mode: f[0], object: f[2], path: name}
	switch {
	case e.mode == modeModule && f[1] == "commit" && f[3] == "-", e.mode == modeFolder && f[1] == "tree" && f[3] == "-":
		return e, true
	case (e.mode == modeFile || e.mode == modeProgram || e.mode == modeLink) && f[1] == "blob":
		var err error
		e.size, err = strconv.ParseInt(f[3], 10, 64)
		return e, err == nil && e.size >= 0 && e.size <= 1<<50
	}
	return e, false
}

func cleanPath(p string) bool {
	if len(p) >= maxPath {
		return false
	}
	for _, name := range strings.Split(p, "/") {
		if name == "" || len(name) > maxPart || name == "." || name == ".." || strings.EqualFold(name, ".git") {
			return false
		}
	}
	return true
}

// moduleURLs reads the address of each submodule. It is never read from another file, whatever this one says.
func (g *git) moduleURLs(ctx context.Context, entries []entry) (map[string]string, error) {
	var file *entry
	for i, e := range entries {
		if e.path == modules {
			file = &entries[i]
		}
	}
	if file == nil {
		return nil, nil
	}
	if file.mode != modeFile && file.mode != modeProgram {
		return nil, fail(badModules)
	}
	if !slices.ContainsFunc(entries, func(e entry) bool { return e.mode == modeModule }) {
		return nil, nil // it says nothing about this commit
	}
	if file.size > maxModules {
		return nil, fail(badModules)
	}
	text, err := g.output(ctx, 4*maxModules, nil, "config", "--no-includes", "--blob="+file.object, "--list", "-z")
	if err != nil {
		if err.Error() == failed || err.Error() == badAnswer {
			err = fail(badModules)
		}
		return nil, err
	}
	paths, urls := map[string][]string{}, map[string][]string{} // by the submodule's name
	for one := range bytes.SplitSeq(text, []byte{0}) {
		key, value, _ := strings.Cut(string(one), "\n")
		if name, found := strings.CutPrefix(key, "submodule."); found {
			if name, found := strings.CutSuffix(name, ".path"); found {
				paths[name] = append(paths[name], value)
			} else if name, found := strings.CutSuffix(name, ".url"); found {
				urls[name] = append(urls[name], value)
			}
		}
	}
	found := map[string]string{} // by its folder
	for name, folders := range paths {
		for _, folder := range folders {
			url := strings.Join(urls[name], "")
			// Nobody could say which counts: two addresses, two folders of one section, or two sections of one folder.
			if _, twice := found[folder]; twice || len(folders) > 1 || len(urls[name]) > 1 {
				url = unclear
			}
			found[folder] = url
		}
	}
	return found, nil
}

// part is the files of one repository in a version.
type part struct {
	git     *git
	folder  string // "" for the main one
	entries []entry
}

// plan finds out which files the version has, before one of them is written.
func plan(ctx context.Context, main *git, commit string, l Allowed, copyOf func(address string) *git, most int64) ([]part, error) {
	places := map[string]string{}
	for _, address := range append([]string{l.Repository}, l.Submodules...) {
		if a, good := parseAddress(address); good {
			places[a.place()] = address
		}
	}
	root, _ := parseAddress(l.Repository) // covers has read it
	r := &room{left: most}
	entries, err := main.list(ctx, commit, r)
	if err != nil {
		return nil, err
	}
	urls, err := main.moduleURLs(ctx, entries)
	if err != nil {
		return nil, err
	}
	parts := []part{{git: main, entries: entries}}
	own := map[string]bool{} // the repositories that the main one has as submodules
	for _, e := range entries {
		if place := modulePlace(root, urls[e.path]); e.mode == modeModule && place != "" {
			own[place] = true
		}
	}
	for _, e := range entries {
		if e.mode != modeModule {
			continue
		}
		about := func(word string) error { return &Failure{Word: word, Folder: e.path} }
		if !utf8.ValidString(e.path) || strings.ContainsFunc(e.path, func(r rune) bool { return !unicode.IsPrint(r) }) {
			return nil, about(badTree) // Git itself has mistaken one name for another here
		}
		url := urls[e.path]
		if url == "" {
			return nil, about(moduleNoAddress)
		}
		place := modulePlace(root, url)
		if place == "" {
			return nil, about(unclearAddress)
		}
		if isEnterprise(place) {
			return nil, about(enterprise)
		}
		address := places[place]
		if address == "" {
			return nil, about(moduleNotAllowed)
		}
		g := copyOf(address)
		if g == nil {
			return nil, about(moduleNotFetched)
		}
		there, err := g.has(ctx, e.object, "")
		if err != nil {
			return nil, err
		}
		if !there {
			return nil, about(moduleCommit)
		}
		r.under = e.path + "/"
		files, err := g.list(ctx, e.object, r)
		if err != nil {
			var known *Failure
			if errors.As(err, &known) {
				known.Folder, known.Inner = e.path, known.Folder
			}
			return nil, err
		}
		outer, _ := parseAddress(address) // from the list, as root's
		if err := g.onlyOwn(ctx, files, own, outer); err != nil {
			var known *Failure
			if errors.As(err, &known) {
				known.Folder = e.path
			}
			return nil, err
		}
		parts = append(parts, part{git: g, folder: e.path, entries: files})
	}
	return parts, nil
}

// onlyOwn refuses a submodule of a submodule whose repository the main one does not have itself. For one that it has,
// nothing is fetched and no folder is made: the main one's own submodule, at its own commit, is what counts.
func (g *git) onlyOwn(ctx context.Context, files []entry, own map[string]bool, outer address) error {
	var inner []string
	for _, e := range files {
		if e.mode == modeModule {
			inner = append(inner, e.path)
		}
	}
	if len(inner) == 0 {
		return nil
	}
	urls, err := g.moduleURLs(ctx, files)
	if err != nil {
		var known *Failure
		if !errors.As(err, &known) || known.Word != badModules {
			return err
		}
		urls = nil // no address of it can be read
	}
	for _, folder := range inner {
		if word, place := nestedWord(own, outer, urls[folder]); word != "" {
			return &Failure{Word: word, Inner: folder, InnerName: place} // "" without an address
		}
	}
	return nil
}

// isEnterprise: that repository has a job, a user and a key of its own.
func isEnterprise(place string) bool { return strings.EqualFold(place, "github.com/odoo/enterprise") }

// writeCommit writes the stored bytes of every file below out, which is empty. No checkout: that may change them, and can
// start programs that the repository names.
func writeCommit(ctx context.Context, main *git, commit string, l Allowed, copyOf func(address string) *git, out string, most int64) (files int, size int64, err error) {
	parts, err := plan(ctx, main, commit, l, copyOf, most)
	if err != nil {
		return 0, 0, err
	}
	root, err := os.OpenRoot(out) // whatever is made below it stays below it
	if err != nil {
		return 0, 0, written(err)
	}
	defer root.Close()
	links := map[string]string{}
	for _, p := range parts {
		n, bytes, err := p.write(ctx, root, links)
		if err != nil {
			return 0, 0, err
		}
		files, size = files+n, size+bytes
	}
	return files, size, writeLinks(ctx, root, links, main.over) // last, so no file is written through one
}

// writeLinks makes the links, and ends like a call of Git when the run is stopped or the disk is full.
func writeLinks(ctx context.Context, root *os.Root, links map[string]string, over func() error) error {
	for name, target := range links {
		if err := context.Cause(ctx); err != nil {
			return err
		}
		if err := over(); err != nil {
			return err
		}
		if err := errors.Join(root.MkdirAll(path.Dir(name), 0o700), root.Symlink(target, name)); err != nil {
			return taken(err)
		}
	}
	return nil
}

func (p part) write(ctx context.Context, root *os.Root, links map[string]string) (files int, size int64, err error) {
	var ask strings.Builder
	var all []entry
	for _, e := range p.entries {
		if e.mode != modeModule {
			all = append(all, e)
			ask.WriteString(e.object + "\n")
		} // a gitlink has no folder of its own: the content number knows no empty ones
	}
	err = p.git.run(ctx, strings.NewReader(ask.String()), func(out io.Reader) error {
		objects := bufio.NewReaderSize(out, 1<<20)
		folder := ""
		for _, e := range all {
			head, err := objects.ReadString('\n')
			if err != nil || head != e.object+" blob "+strconv.FormatInt(e.size, 10)+"\n" {
				return fail(failed)
			}
			name := path.Join(p.folder, e.path)
			content := io.LimitReader(objects, e.size)
			if e.mode == modeLink {
				if e.size == 0 || e.size >= maxPath {
					return fail(badTree)
				}
				target, err := io.ReadAll(content)
				if err != nil || int64(len(target)) != e.size || bytes.IndexByte(target, 0) >= 0 {
					return fail(badTree)
				}
				if _, twice := links[name]; twice {
					return fail(badTree)
				}
				links[name] = string(target)
			} else {
				if dir := path.Dir(name); dir != folder {
					if err := root.MkdirAll(dir, 0o700); err != nil {
						return taken(err)
					}
					folder = dir
				}
				if err := writeFile(root, name, e, content); err != nil {
					return err
				}
			}
			if end, err := objects.ReadByte(); err != nil || end != '\n' {
				return fail(failed)
			}
			files, size = files+1, size+e.size
		}
		return nil
	}, "cat-file", "--batch", "--buffer")
	return files, size, err
}

func writeFile(root *os.Root, name string, e entry, content io.Reader) error {
	mode := os.FileMode(0o600)
	if e.mode == modeProgram {
		mode = 0o700
	}
	f, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, mode)
	if err != nil {
		return taken(err)
	}
	n, err := io.Copy(f, content)
	if err := errors.Join(err, f.Close()); err != nil {
		return written(err)
	}
	if n != e.size {
		return fail(failed)
	}
	return nil
}

// taken is an error of making a file: that its name is taken, by another file, a folder or a link, is a fault of the tree.
func taken(err error) error {
	if errors.Is(err, unix.EEXIST) || errors.Is(err, unix.ENOTDIR) || errors.Is(err, unix.EISDIR) || errors.Is(err, unix.ENAMETOOLONG) {
		return fail(badTree)
	}
	return written(err)
}
