// Package place is the job that puts a fetched commit in place as a release. It runs as root and starts no program, no
// Git either. What it copies from lies in a folder of the fetch job's user, who can change every file at every moment:
// so it goes down folder by folder without following a link, takes only that user's own files, and counts the content
// number over its own copy. It alone creates and deletes release folders.
package place

import (
	"context"
	"errors"
	"io"
	"io/fs"
	"os"
	"slices"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// The reasons to refuse. SHISO has the text for each (platform/source/placement.py).
const (
	badRequest      = "bad_request"
	locked          = "locked"
	badState        = "bad_state"
	unfinished      = "unfinished"   // a run of the deploy job has to be repaired first
	linkChanged     = "link_changed" // "current" is not as a deploy makes it
	nameTaken       = "name_taken"   // the release is there, and is not this one
	notFetched      = "not_fetched"
	tooManyReleases = "too_many_releases"
	diskFull        = "disk_full"
	cannotWrite     = "cannot_write"
	versionSize     = "version_size"
	badTree         = "bad_tree"
	badLink         = "bad_link"
	tooManyLinks    = "too_many_links"
	linksTooLong    = "links_too_long"
	linksTooTangled = "links_too_tangled" // following them costs too much
	moduleTooDeep   = "module_too_deep"
	contentNumber   = "content_number"
)

// refusal is why a run places nothing, with the folder it is about when there is one.
type refusal struct{ word, folder string }

func (r *refusal) Error() string { return r.word }

func refuse(word string) error { return &refusal{word: word} }

const (
	// The names in releases/ that start with a dot are no releases: what a run has not finished, and what it removes.
	placing = ".placing"
	going   = ".going"
	// The good ends.
	Placed       = "placed"
	AlreadyThere = "already_there"
	Refused      = "refused"
)

// Job is one run. Each folder is opened by the caller, who has looked that only root can write on the way to it.
type Job struct {
	Environment int64
	Request     *os.Root // where the agent leaves the request; this job only reads there
	Records     *os.Root // /var/lib/shiso-deploy/<id>: the lock and the state
	Folder      *os.Root // /opt/shiso/envs/<id>: the link "current" and releases/
	Store       *os.Root // the fetch job's store: ready/<commit>/code; its owner is that job's user
	UID         int      // root, who owns every release
	Out         io.Writer

	most int64           // bytes of one release, 0: releases.MostBytes
	free uint64          // percent of the disk that stays free; releases.KeepFree always does
	step func(at string) // the tests change files and end the process here
}

func (j Job) at(where string) {
	if j.step != nil {
		j.step(where)
	}
}

// Run does what the request says and writes the answer, in the form of the deploy job.
func (j Job) Run(ctx context.Context) int {
	out := deploy.Output{W: j.Out}
	r, err := readRequest(j.Request)
	if err != nil {
		out.Fail(badRequest)
		return 1
	}
	out.Start(r.ID)
	result := deploy.Result{"result": {Refused}, "release": {r.Release}}
	done, there, err := j.run(ctx, r)
	if err != nil && ctx.Err() != nil {
		return 1 // ended from outside: no answer of ours, so what systemd says of the end counts, as time_limit
	}
	if err == nil {
		result["result"] = []string{done}
	} else {
		var known *refusal
		if !errors.As(err, &known) {
			known = &refusal{word: word(err)}
		}
		result["reason"] = []string{known.word}
		if known.folder != "" {
			result["folder"] = []string{shown(known.folder)}
		}
	}
	if there { // only who had the lock can say what is there
		result[deploy.Releases] = j.present()
	}
	out.Done(result)
	if err != nil {
		os.Stderr.WriteString("place: " + shown(err.Error()) + "\n") // for the journal; a name in it could be a line of its own
		return 1
	}
	return 0
}

func word(err error) string {
	if errors.Is(err, unix.ENOSPC) || errors.Is(err, unix.EDQUOT) {
		return diskFull
	}
	return cannotWrite
}

// run takes the lock, which the deploy job and the command that allows deploys take too. Before it has the lock and has
// seen that no change is unfinished, it writes and removes nothing.
func (j Job) run(ctx context.Context, r Request) (done string, held bool, err error) {
	if r.Environment != j.Environment {
		return "", false, refuse(badRequest)
	}
	lock, err := deploy.Lock(j.Records, 0)
	if errors.Is(err, deploy.ErrLocked) {
		return "", false, refuse(locked)
	} else if err != nil {
		return "", false, refuse(badState)
	}
	defer lock.Close()
	state, err := j.state()
	if err != nil {
		return "", false, err
	}
	if state.Change != nil || !j.runDone() {
		return "", false, refuse(unfinished)
	}
	all, err := releases.Below(j.Folder, "releases", j.UID)
	if err != nil {
		return "", false, refuse(badState)
	}
	defer all.Close()
	done, err = j.place(ctx, r, state, all)
	return done, true, err
}

func (j Job) state() (deploy.State, error) {
	raw, err := j.Records.ReadFile(deploy.StateFile)
	if err != nil {
		return deploy.State{}, refuse(badState)
	}
	state, err := deploy.ParseState(raw)
	if err != nil {
		return deploy.State{}, refuse(badState)
	}
	return state, nil
}

// runDone says whether no run of a deploy is open. A record that cannot be read is one of a run that is not done.
func (j Job) runDone() bool {
	raw, err := deploy.ReadRecord(j.Records, deploy.RunFile, j.UID)
	if err != nil {
		return errors.Is(err, fs.ErrNotExist)
	}
	run, err := deploy.ParseRun(raw)
	return err == nil && run.Phase == deploy.RunDone
}

func (j Job) place(ctx context.Context, r Request, state deploy.State, all *os.Root) (string, error) {
	protected, err := j.protected(r, state) // before anything is removed: it can refuse
	if err != nil {
		return "", err
	}
	for _, left := range []string{placing, going} { // of a run that was ended
		if err := remove(all, left); err != nil {
			return "", err
		}
	}
	if _, err := all.Lstat(r.Release); err == nil {
		return j.there(r)
	} else if !errors.Is(err, fs.ErrNotExist) {
		return "", err
	}
	source, uid, err := j.source(r.Commit)
	if err != nil {
		return "", err
	}
	defer source.Close()
	if err := j.clear(ctx, all, protected); err != nil {
		return "", err
	}
	if err := j.room(all, 0); err != nil {
		return "", err
	}
	if err := j.make(ctx, r, source, uid, all); err != nil {
		return "", errors.Join(err, remove(all, placing))
	}
	return Placed, nil
}

// protected are the releases that stay, whatever the request says: what "current" leads to, what the state names as
// running, what the record of the releases in use names, and the one that is asked for. What the request holds comes on
// top.
func (j Job) protected(r Request, state deploy.State) ([]string, error) {
	raw, err := deploy.ReadRecord(j.Records, deploy.InUseFile, j.UID)
	if err != nil {
		return nil, refuse(badState)
	}
	used, err := deploy.ParseInUse(raw)
	if err != nil {
		return nil, refuse(badState)
	}
	protected := append([]string{r.Release}, r.Keep...)
	protected = append(protected, used.Saved...)
	if used.Back != nil {
		protected = append(protected, *used.Back)
	}
	switch target, err := j.Folder.Readlink("current"); {
	case errors.Is(err, fs.ErrNotExist):
	case err != nil:
		return nil, refuse(linkChanged)
	default:
		name, found := strings.CutPrefix(target, "releases/")
		if !found || !statement.ValidName(name) {
			return nil, refuse(linkChanged)
		}
		protected = append(protected, name)
	}
	if state.Current != nil {
		protected = append(protected, state.Current.Name)
	}
	return protected, nil
}

// there is the answer for a release that is there. It is never opened for writing.
func (j Job) there(r Request) (string, error) {
	record, err := releases.Find(j.Folder, r.Release, j.UID)
	if err != nil || record.Commit != r.Commit || record.ContentNumber != r.ContentNumber || len(record.Packages) > 0 || record.Enterprise != nil {
		return "", refuse(nameTaken)
	}
	return AlreadyThere, nil
}

// clear removes every release that nothing protects, and says when there is no place for one more.
func (j Job) clear(ctx context.Context, all *os.Root, protected []string) error {
	entries, err := list(all)
	if err != nil {
		return err
	}
	kept := 0
	for _, e := range entries {
		if slices.Contains(protected, e.Name()) {
			kept++
			continue
		}
		if err := context.Cause(ctx); err != nil { // one that is begun is finished, the next is not begun
			return err
		}
		// Before it loses its name: with a mount in it, it stays as it is.
		if e.IsDir() {
			if err := folders(ctx, all, e.Name(), "releases/"+e.Name(), func(*os.Root, string) error { return nil }); err != nil {
				return err
			}
		}
		// Its name first: a run that is ended here leaves no half release under a name that counts.
		if err := all.Rename(e.Name(), going); err != nil {
			return err
		}
		j.at("removing")
		if err := remove(all, going); err != nil {
			return err
		}
	}
	if kept >= releases.Most {
		return refuse(tooManyReleases)
	}
	return nil
}

// room says whether size more bytes leave the reserve free.
func (j Job) room(all *os.Root, size int64) error {
	f, err := all.Open(".")
	if err != nil {
		return err
	}
	defer f.Close()
	var st unix.Statfs_t
	if err := unix.Fstatfs(int(f.Fd()), &st); err != nil {
		return err
	}
	st.Bavail -= min(st.Bavail, uint64(size+releases.Block-1)/uint64(max(st.Bsize, 1)))
	if releases.Short(st, j.free) {
		return refuse(diskFull)
	}
	return nil
}

// present are the releases that are there now.
func (j Job) present() (names []string) {
	all, err := releases.Below(j.Folder, "releases", j.UID)
	if err != nil {
		return nil
	}
	defer all.Close()
	entries, _ := list(all)
	for _, e := range entries {
		if statement.ValidName(e.Name()) && len(names) <= releases.Most {
			names = append(names, e.Name())
		}
	}
	slices.Sort(names)
	return names
}

// source opens the files that the fetch job wrote for the commit, and says whose they have to be: the owner of the
// store, which is that job's user.
func (j Job) source(commit string) (code *os.Root, uid int, err error) {
	info, err := j.Store.Stat(".")
	if err != nil {
		return nil, 0, refuse(notFetched)
	}
	uid = int(info.Sys().(*syscall.Stat_t).Uid)
	ready, err := releases.Below(j.Store, "ready", uid)
	if err != nil {
		return nil, 0, refuse(notFetched)
	}
	defer ready.Close()
	version, err := releases.Below(ready, commit, uid)
	if err != nil {
		return nil, 0, refuse(notFetched)
	}
	defer version.Close()
	if record, err := version.Lstat(recordFile); err != nil || !record.Mode().IsRegular() { // without it a version is not whole
		return nil, 0, refuse(notFetched)
	}
	if code, err = releases.Below(version, "code", uid); err != nil {
		return nil, 0, refuse(notFetched)
	}
	return code, uid, nil
}
