package fetch

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"golang.org/x/sys/unix"
)

// Git is called as SHISO's own Git service calls it (platform/source/git_service/git.py). A test compares the two.
var (
	settings = []string{
		"core.hooksPath=/dev/null",
		"credential.helper=",
		"protocol.allow=never",
		"protocol.https.allow=always",
		"protocol.ssh.allow=always",
		"http.followRedirects=false",
		"fetch.fsckObjects=true",
		"fetch.unpackLimit=1", // what comes is always one pack, never thousands of files
		"gc.auto=0",
		"pack.threads=1",
		"pack.windowMemory=64m",
		"maintenance.auto=false",
	}
	environment = []string{
		"LC_ALL=C", // failures below reads what Git says
		"GIT_CONFIG_NOSYSTEM=1",
		"GIT_TERMINAL_PROMPT=0",
		"GIT_NO_REPLACE_OBJECTS=1", // a commit is what its number says
	}
)

type failure struct {
	form *regexp.Regexp
	word string
}

// failures are what Git, ssh and curl say, and SHISO's word for it. A host can write into this text, so only the word
// is passed on, never the text. The first that fits counts.
var failures = []failure{
	{regexp.MustCompile(`Host key verification failed|[Cc]ertificate`), "host_unknown"},
	{regexp.MustCompile(`mismatched algorithms|unknown object format`), sha256Numbers},
	{regexp.MustCompile(`returned error: 30\d|from redirection`), "redirect"},
	{regexp.MustCompile(`couldn't find remote ref`), branchGone},
	{regexp.MustCompile(`Permission denied \(`), "key_refused"},
	{regexp.MustCompile(`not found|does not appear to be a git repository|could not be found` +
		`|could not read Username|returned error: 40[134]`), "not_found"},
	{regexp.MustCompile(`[Cc]onnection (refused|timed out|closed|reset)|[Cc]ould ?n.t connect|unreachable` +
		`|No route to host|Failed to connect|Could not resolve`), "unreachable"},
}

var (
	quoted   = regexp.MustCompile(`'[^'\n]*'`) // the address, which could fit by accident
	noSpace  = regexp.MustCompile(`No space left on device|Disk quota exceeded`)
	nameless = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

func sshOptions(known, agent string) [][2]string {
	return [][2]string{
		{"UserKnownHostsFile", known}, {"GlobalKnownHostsFile", "/dev/null"}, {"StrictHostKeyChecking", "yes"}, {"UpdateHostKeys", "no"},
		{"BatchMode", "yes"}, {"PreferredAuthentications", "publickey"}, {"IdentityAgent", agent}, {"IdentityFile", "none"},
		{"ForwardAgent", "no"}, {"ProxyCommand", "none"}, {"ControlPath", "none"},
	}
}

const (
	heads, tags = "refs/heads/", "refs/tags/"

	// Room for the names of some 100,000 branches, as in SHISO: a host that names more ends in an error, not in a full
	// memory.
	maxNames = 8 << 20
	maxSaid  = 64 << 10
	mostPack = 50 // each fetch leaves one, and each is a file more that Git opens
	keepFree = 10 // percent of the disk, at least
)

// git is Git for one bare copy.
type git struct {
	copy, work string // work is its home folder, which holds nothing of anybody's
	programs   string
	settings   []string
	env        []string
	over       func() error // why it may not go on
}

func gitIn(copy, work string, free uint64) *git {
	return &git{copy: copy, work: work, programs: SystemPrograms, over: func() error { return enoughFree(work, free) }}
}

func enoughFree(folder string, percent uint64) error {
	var st unix.Statfs_t
	if err := unix.Statfs(folder, &st); err != nil {
		return fail(cannotWrite)
	}
	if short(st, percent) {
		return fail(diskFull)
	}
	return nil
}

// short says whether too little of the disk is free: of its space, or of the files that it can hold.
func short(st unix.Statfs_t, percent uint64) bool {
	return st.Bavail < st.Blocks/100*max(percent, keepFree) || st.Ffree < st.Files/100*keepFree // Files is 0 where there is no limit
}

// run hands Git's output to read. An error is always a word of SHISO's.
func (g *git) run(ctx context.Context, stdin io.Reader, read func(io.Reader) error, args ...string) error {
	var all []string
	for _, s := range append(settings[:len(settings):len(settings)], g.settings...) {
		all = append(all, "-c", s)
	}
	cmd := exec.Command(find(g.programs, "git"), append(append(all, "--git-dir="+g.copy), args...)...)
	cmd.Dir, cmd.Stdin = g.work, stdin
	cmd.Env = slices.Concat(environment, []string{"PATH=" + g.programs, "HOME=" + g.work}, g.env)
	said := &firstBytes{}
	cmd.Stderr = said
	err := follow(ctx, cmd, g.over, read)
	var known *Failure
	switch {
	case err == nil:
		return nil
	case errors.As(err, &known):
		return known
	case noSpace.Match(said.b), errors.Is(err, unix.ENOSPC), errors.Is(err, unix.EDQUOT):
		return fail(diskFull)
	case !isExit(err):
		return fail(failed)
	}
	text := quoted.ReplaceAll(said.b, nil)
	for _, f := range failures {
		if f.form.Match(text) {
			return fail(f.word)
		}
	}
	return fail(failed)
}

func isExit(err error) bool {
	var exit *exec.ExitError
	return errors.As(err, &exit)
}

// firstBytes keeps the beginning of what a program says.
type firstBytes struct{ b []byte }

func (f *firstBytes) Write(p []byte) (int, error) {
	f.b = append(f.b, p[:min(len(p), maxSaid-len(f.b))]...)
	return len(p), nil
}

// output is run for a short answer.
func (g *git) output(ctx context.Context, most int64, stdin io.Reader, args ...string) (text []byte, err error) {
	err = g.run(ctx, stdin, func(r io.Reader) error {
		var err error
		if text, err = io.ReadAll(io.LimitReader(r, most+1)); err == nil && int64(len(text)) > most {
			err = fail(badAnswer)
		}
		return err
	}, args...)
	return text, err
}

// Repository is one repository on a Git host, and the copy of it on this server.
type Repository struct {
	Address   string
	HostKeys  []string // HOST TYPE KEY, as in a known_hosts file; those of other hosts do not count
	Key       string   // an Ed25519 key in OpenSSH's form; over HTTPS there is none
	Copy      string   // a bare copy, made when there is none
	Work      string   // an empty folder on the same disk, for this call alone
	Filter    string   // as for "git fetch --filter", "" for everything
	Depth     int      // of the history, 0 for all of it
	Most      int64    // bytes that the copy may have
	Authority string   // a file with the certificates that an HTTPS host may have, "" for the system's
	Programs  string   // the folders with Git and ssh, "" for the system's
	Free      uint64   // percent of the disk that stays free; a tenth always does
}

// Fetch brings the copy up to date with all branches and tags, and says which object each of them names. What is new
// waits in the work folder until all of it is there and Git has checked it; only then does it join the copy, and only then
// do the branches move. So a fetch that ends anywhere leaves the copy as it was.
func (r Repository) Fetch(ctx context.Context) (refs map[string]string, err error) {
	a, good := parseAddress(r.Address)
	if !good {
		return nil, fail(notAllowed)
	}
	g := gitIn(r.Copy, r.Work, r.Free)
	if r.Programs != "" {
		g.programs = r.Programs
	}
	if err := prepare(r.Copy); err != nil {
		return nil, written(err)
	}
	if !a.ssh {
		if r.Authority != "" {
			g.settings = append(g.settings, "http.sslCAInfo="+r.Authority)
		}
		return r.fetch(ctx, g, true)
	}
	var known strings.Builder
	for _, line := range r.HostKeys {
		if host, key, _ := strings.Cut(line, " "); strings.EqualFold(host, a.hostLine()) {
			fmt.Fprintf(&known, "%s %s\n", a.hostLine(), key)
		}
	}
	if known.Len() == 0 {
		return nil, fail(noHostKey)
	}
	if err := os.WriteFile(r.Work+"/known_hosts", []byte(known.String()), 0o600); err != nil {
		return nil, written(err)
	}
	err = withAgent(ctx, g.programs, r.Work, r.Key, func(socket string) error {
		command := []string{find(g.programs, "ssh"), "-F", "/dev/null"}
		for _, o := range sshOptions(r.Work+"/known_hosts", socket) {
			command = append(command, "-o", o[0]+"="+o[1])
		}
		for i, part := range command {
			command[i] = "'" + strings.ReplaceAll(part, "'", `'\''`) + "'"
		}
		g.env = append(g.env, "GIT_SSH_COMMAND="+strings.Join(command, " "), "GIT_SSH_VARIANT=ssh")
		refs, err = r.fetch(ctx, g, false)
		return err
	})
	return refs, err
}

func (r Repository) fetch(ctx context.Context, g *git, https bool) (map[string]string, error) {
	var listed []byte
	err := askHost(g, https, func() (err error) {
		listed, err = g.output(ctx, maxNames, nil, "ls-remote", "--heads", "--tags", "--refs", r.Address)
		return err
	})
	if err != nil {
		return nil, err
	}
	asked := map[string]bool{}
	var stdin strings.Builder
	for line := range strings.Lines(string(listed)) {
		number, ref, _ := strings.Cut(strings.TrimSuffix(line, "\n"), "\t")
		if nameless.MatchString(number) {
			return nil, fail(sha256Numbers)
		}
		// A name that Git itself would not take is left out, as in SHISO.
		if name, found := cutKind(ref); found && commitRe.MatchString(number) && isBranch(name) && !asked[ref] {
			asked[ref] = true
			stdin.WriteString(ref + "\n")
		}
	}
	if len(asked) == 0 {
		return nil, written(setRefs(r.Copy, nil))
	}
	incoming, objects := r.Work+"/incoming", r.Copy+"/objects"
	if err := os.Mkdir(incoming, 0o700); err != nil {
		return nil, written(err)
	}
	before, free := size(objects), g.over
	args := []string{"fetch", "--no-tags", "--no-recurse-submodules", "--stdin"}
	if r.Filter != "" {
		args = append(args, "--filter="+r.Filter)
	}
	if r.Depth > 0 {
		args = append(args, fmt.Sprintf("--depth=%d", r.Depth))
	}
	g.env = append(g.env, "GIT_OBJECT_DIRECTORY="+incoming, "GIT_ALTERNATE_OBJECT_DIRECTORIES="+objects)
	g.over = func() error {
		if before+size(incoming) > r.Most {
			return fail(tooLarge)
		}
		return free()
	}
	err = askHost(g, https, func() error {
		_, err := g.output(ctx, maxNames, strings.NewReader(stdin.String()), append(args, r.Address)...)
		return err
	})
	if err != nil {
		return nil, err
	}
	refs, err := fetchedRefs(r.Copy + "/FETCH_HEAD")
	if err != nil {
		return nil, err
	}
	for ref := range asked {
		if refs[ref] == "" || len(refs) != len(asked) {
			return nil, fail(failed)
		}
	}
	// Again without what Git wrote into the configuration: a copy with a filter would else ask the host by itself.
	return refs, written(errors.Join(moveIn(incoming, objects), setRefs(r.Copy, refs), prepare(r.Copy)))
}

func cutKind(ref string) (name string, found bool) {
	if name, found = strings.CutPrefix(ref, heads); !found {
		name, found = strings.CutPrefix(ref, tags)
	}
	return name, found
}

// askHost is for a command that talks to the host. Over HTTPS a host may offer Git's old form, plain files, and for what
// comes that way Git leaves out its check of the objects. No setting turns that form off, but Git notes the version of the
// protocol it agreed on, and for the old form there is none.
func askHost(g *git, https bool, ask func() error) error {
	if !https {
		return ask()
	}
	notes := g.work + "/notes"
	os.Remove(notes)
	before := g.env
	g.env = append(g.env[:len(g.env):len(g.env)], "GIT_TRACE2_EVENT="+notes)
	err := ask()
	g.env = before
	if err != nil && err.Error() != failed { // what comes in the old form can also end in an error of Git's
		return err
	}
	f, openErr := os.Open(notes)
	if openErr != nil {
		return errors.Join(err, fail(failed))
	}
	defer f.Close()
	for lines := bufio.NewReader(f); ; {
		line, end := lines.ReadBytes('\n')
		var note struct {
			Key string `json:"key"`
		}
		if json.Unmarshal(line, &note) == nil && note.Key == "negotiated-version" {
			return err
		}
		if end != nil {
			return fail(oldForm)
		}
	}
}

var fetched = regexp.MustCompile(`^([0-9a-f]{40})\t(?:not-for-merge)?\t(branch|tag) '(\S+)' of `)

func fetchedRefs(path string) (map[string]string, error) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > 4*maxNames {
		return nil, fail(badAnswer)
	}
	text, err := os.ReadFile(path)
	if err != nil {
		return nil, fail(failed)
	}
	refs := map[string]string{}
	for line := range strings.Lines(string(text)) {
		if m := fetched.FindStringSubmatch(line); m != nil {
			refs[map[string]string{"branch": heads, "tag": tags}[m[2]]+m[3]] = m[1]
		}
	}
	return refs, nil
}

// prepare makes the copy, or removes from it whatever Git would read there but the objects and the names of the branches:
// a configuration, hooks, a pointer to another folder, and what a killed fetch left.
func prepare(copy string) error {
	if err := os.MkdirAll(copy, 0o700); err != nil {
		return err
	}
	packs, _ := filepath.Glob(copy + "/objects/pack/*.pack")
	for _, pack := range packs { // without its index it is of a fetch that was cut off, and only takes room
		if _, err := os.Lstat(strings.TrimSuffix(pack, ".pack") + ".idx"); errors.Is(err, fs.ErrNotExist) {
			if err := os.Remove(pack); err != nil {
				return err
			}
		}
	}
	if len(packs) > mostPack {
		// shortcut: it is fetched anew instead of joined, which would need its space twice; join them when that costs
		// too much time
		if err := os.RemoveAll(copy + "/objects"); err != nil {
			return err
		}
		os.Remove(copy + "/shallow")
	}
	entries, err := os.ReadDir(copy)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if !slices.Contains([]string{"objects", "packed-refs", "shallow"}, e.Name()) {
			if err := os.RemoveAll(filepath.Join(copy, e.Name())); err != nil {
				return err
			}
		}
	}
	return errors.Join(os.RemoveAll(copy+"/objects/info"), os.MkdirAll(copy+"/objects/pack", 0o700), os.MkdirAll(copy+"/refs/heads", 0o700), // Git wants the folders
		os.WriteFile(copy+"/config", []byte("[core]\n\trepositoryformatversion = 0\n\tbare = true\n"), 0o600), os.WriteFile(copy+"/HEAD", []byte("ref: "+heads+"main\n"), 0o600))
}

func size(folder string) (total int64) {
	filepath.WalkDir(folder, func(_ string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() { // Git renames its files meanwhile
			if info, err := d.Info(); err == nil {
				total += info.Size()
			}
		}
		return nil
	})
	return total
}

// moveIn moves the index of a pack last: Git looks at a pack only once it has one.
func moveIn(incoming, objects string) error {
	var files []string
	err := filepath.WalkDir(incoming, func(p string, d fs.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() && !strings.HasSuffix(p, ".keep") {
			files = append(files, strings.TrimPrefix(p, incoming))
		}
		return err
	})
	slices.SortStableFunc(files, func(a, b string) int {
		return bytes.Compare([]byte{isIndex(a)}, []byte{isIndex(b)})
	})
	for _, f := range files {
		if err == nil {
			err = errors.Join(os.MkdirAll(filepath.Dir(objects+f), 0o700), os.Rename(incoming+f, objects+f))
		}
	}
	return err
}

func isIndex(name string) byte {
	if strings.HasSuffix(name, ".idx") {
		return 1
	}
	return 0
}

// setRefs gives the copy these names and no others. All of them are lines of one file: as files of their own, the names a
// host chooses would fill the disk with folders.
func setRefs(copy string, refs map[string]string) error {
	names := make([]string, 0, len(refs))
	for ref := range refs {
		names = append(names, ref)
	}
	slices.Sort(names)
	text := strings.Builder{}
	text.WriteString("# pack-refs with: sorted \n")
	for _, ref := range names {
		text.WriteString(refs[ref] + " " + ref + "\n")
	}
	return errors.Join(os.WriteFile(copy+"/packed-refs.new", []byte(text.String()), 0o600), os.Rename(copy+"/packed-refs.new", copy+"/packed-refs"))
}

// has says whether a branch or tag of the copy holds the commit; with a branch, whether that one does.
func (g *git) has(ctx context.Context, commit, branch string) (bool, error) {
	kind, err := g.output(ctx, maxSaid, strings.NewReader(commit+"\n"), "cat-file", "--batch-check=%(objecttype)")
	if err != nil || string(kind) != "commit\n" {
		return false, err
	}
	refs := []string{heads, tags}
	if branch != "" {
		refs = []string{heads + branch}
	}
	names, err := g.output(ctx, 4*maxNames, nil, append([]string{"for-each-ref", "--contains=" + commit, "--format=%(refname)"}, refs...)...)
	if branch == "" {
		return len(names) > 0, err
	}
	// The question also finds what lies below a branch of that name.
	return slices.Contains(strings.Split(string(names), "\n"), heads+branch), err
}

// written is SHISO's word for an error of the disk.
func written(err error) error {
	var known *Failure
	switch {
	case err == nil:
		return nil
	case errors.As(err, &known):
		return known
	case errors.Is(err, unix.ENOSPC), errors.Is(err, unix.EDQUOT):
		return fail(diskFull)
	}
	return fail(cannotWrite)
}
