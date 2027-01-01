package deploy

import (
	"bytes"
	"context"
	"errors"
	"io/fs"
	"os"
	"slices"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	linkName = "current"
	halfLink = linkName + ".new"
)

var (
	ErrUnfinished  = &release.Refusal{Code: "unfinished", Msg: "an earlier change is not finished"}
	ErrNoChange    = &release.Refusal{Code: "no_change", Msg: "there is no change to finish"}
	ErrNotAccepted = &release.Refusal{Code: "not_accepted", Msg: "this is not the order that was accepted last"}
	ErrLinkChanged = &release.Refusal{Code: "link_changed", Msg: "somebody other than SHISO changed the link " + linkName}
)

// Environment is one environment on the disk. Only root can write in both folders, and one process at a time works
// with them.
//
// A change is Accept, then Apply, then what the caller does with the new release, then Finish. Until Finish has written the state,
// Restore puts everything back; after it, all is new. A start of the job calls Restore first, so a change that was cut
// off anywhere ends as all old or all new.
type Environment struct {
	Folder  *os.Root // /opt/shiso/envs/<id>: the releases and the link
	Records *os.Root // /var/lib/shiso-deploy/<id>: the state
	UID     int      // root; who owns every release
	State   State    // as it was read from Records

	Server string // "/": what the paths below start from
	Place  string // the environment's folder as its Odoo sees it
	Conf   string // the odoo.conf that may be changed; "": nobody has looked whether it may

	Now func() time.Time // the clock; nil: no recorded number counts as too far ahead of it

	step  func()                  // the tests end the process here
	write func(text string) error // the tests fill the disk here; nil: writeState
	sync  func() error            // the tests look here at what comes first; nil: syncfs
}

func (e *Environment) at() {
	if e.step != nil {
		e.step()
	}
}

func (e *Environment) save(s State) error {
	write := e.write
	if write == nil {
		write = e.writeState
	}
	return written(write(s.Text()))
}

func target(r *releases.Record) string {
	if r == nil {
		return ""
	}
	return "releases/" + r.Name
}

// pointsAt says whether the link leads to this release; for nil, whether there is none.
func (e *Environment) pointsAt(r *releases.Record) bool {
	now, err := e.Folder.Readlink(linkName)
	if r == nil {
		return errors.Is(err, fs.ErrNotExist)
	}
	return err == nil && now == target(r)
}

// CheckLink is an error when the link is not as the last deploy left it, or its release is not there any more.
func (e *Environment) CheckLink() error {
	if !e.pointsAt(e.State.Current) {
		return ErrLinkChanged
	}
	if e.State.Current == nil {
		return nil
	}
	_, err := releases.Find(e.Folder, e.State.Current.Name, e.UID)
	return err
}

// Accept uses up a verified order before anything is done for it: from here on no order with its number or a lower one
// counts, whatever becomes of this one.
func (e *Environment) Accept(o statement.Statement) error {
	if e.State.Change != nil {
		return ErrUnfinished
	}
	var now time.Time
	if e.Now != nil {
		now = e.Now()
	}
	next, err := e.State.Use(o.Number, now)
	if err != nil {
		return err
	}
	e.at()
	if err := e.save(next); err != nil {
		return err
	}
	e.State = next
	return nil
}

// Remember keeps a number that is known only from the record of the last run, before that record is replaced.
func (e *Environment) Remember(number int64) error {
	if number <= 0 || e.State.Spent(number) {
		return nil
	}
	next := e.State.remember(number)
	if err := e.save(next); err != nil {
		return err
	}
	e.State = next
	return nil
}

// named says whether the record of the release is the one that the order names. It becomes what runs here, and the next
// order by rule is measured by it. The version text of Odoo can differ, because Odoo may have been renewed since the
// release was placed; that the order names the Odoo that runs now, Verify has checked.
func named(r releases.Record, d *statement.Deploy) bool {
	return r.Commit == d.Release.Commit && r.ContentNumber == d.Release.ContentNumber && slices.Equal(r.Packages, d.Packages) &&
		statement.SameEnterprise(r.Enterprise, d.Enterprise)
}

// onDisk makes the files of a release outlast a power cut, with one call instead of one for each file. It is done here
// and not only where the release is placed, because here the link begins to lead to it.
func (e *Environment) onDisk(name string) error {
	if e.sync != nil {
		return e.sync()
	}
	f, err := e.Folder.Open("releases/" + name) // it can be on another disk than the link
	if err != nil {
		return err
	}
	return errors.Join(unix.Syncfs(int(f.Fd())), f.Close())
}

// Ready is every look that Apply takes at an order before it changes anything. The error is ErrLinkChanged,
// releases.ErrBadRelease or ErrConfChanged, and anything else says why odoo.conf may not be changed.
func (e *Environment) Ready(ctx context.Context, o statement.Statement) error {
	_, folders, err := e.ready(ctx, o.Deploy)
	if folders != nil {
		folders.Close()
	}
	return err
}

// ready is the release of the order, and the change of odoo.conf, which the caller closes; nil for none.
func (e *Environment) ready(ctx context.Context, d *statement.Deploy) (releases.Record, *confChange, error) {
	if !e.pointsAt(e.State.Current) {
		return releases.Record{}, nil, ErrLinkChanged
	}
	// The record first, which is cheap; the files after odoo.conf, which reading them all can take a while.
	if _, err := e.ordered(releases.Find, d); err != nil {
		return releases.Record{}, nil, err
	}
	var folders *confChange
	if a := d.AddonsPath; a != nil {
		var err error
		if folders, err = e.changeOf(a, d.Release.Name); err != nil {
			return releases.Record{}, nil, err
		}
	}
	check := func(env *os.Root, name string, uid int) (releases.Record, error) {
		return releases.Check(ctx, env, name, uid)
	}
	next, err := e.ordered(check, d)
	if err != nil && folders != nil {
		folders.Close()
		folders = nil
	}
	return next, folders, err
}

// ordered reads the release of the order with look. Every error is releases.ErrBadRelease.
func (e *Environment) ordered(look func(*os.Root, string, int) (releases.Record, error), d *statement.Deploy) (releases.Record, error) {
	r, err := look(e.Folder, d.Release.Name, e.UID)
	switch {
	case err != nil && !errors.Is(err, releases.ErrBadRelease):
		err = errors.Join(releases.ErrBadRelease, err)
	case err == nil && !named(r, d):
		err = errors.Join(releases.ErrBadRelease, errors.New("it is not the one that the order names"))
	}
	return r, err
}

// Apply lets the link lead to the finished release of the order that was accepted last, and writes the folders of the
// order into odoo.conf. After an error everything is as before, or the next start makes it so.
func (e *Environment) Apply(o statement.Statement) error {
	if e.State.Change != nil {
		return ErrUnfinished
	}
	if o.Deploy == nil || o.Number != e.State.LastNumber {
		return ErrNotAccepted
	}
	next, folders, err := e.ready(context.Background(), o.Deploy)
	if err != nil {
		return err
	}
	if folders != nil {
		defer folders.Close()
		if err := folders.clean(); err != nil { // found now, while nothing has changed
			return err
		}
	}
	if err := e.onDisk(next.Name); err != nil {
		return written(err)
	}
	phase := phaseLink
	if folders != nil {
		if phase, err = phaseConf, e.keep(folders.saved); err != nil {
			return errors.Join(err, e.forget())
		}
	}
	e.State.Change = &Change{New: next, Phase: phase}
	e.at()
	err = e.save(e.State)
	if err == nil {
		e.at()
		err = written(e.point(&next))
	}
	if err == nil && folders != nil {
		err = folders.replace(folders.text, e.at)
	}
	if err != nil {
		return errors.Join(err, e.Restore())
	}
	return nil
}

// Finish makes the new release the one that runs: from here on nothing goes back. An error means that it does not run.
func (e *Environment) Finish() error {
	if e.State.Change == nil {
		return ErrNoChange
	}
	if !e.pointsAt(&e.State.Change.New) {
		return ErrLinkChanged
	}
	done := e.State
	done.Current, done.Change = &e.State.Change.New, nil
	e.at()
	if err := e.save(done); err != nil {
		return err
	}
	e.State = done
	e.forget() // what stays is taken away by the next start
	return nil
}

// Restore puts back what an unfinished change replaced. It needs nothing but the state: no order, no release that is
// still whole, no Odoo. Without such a change it only takes away what was kept for one that has ended.
func (e *Environment) Restore() error {
	if e.State.Change == nil {
		return e.forget()
	}
	if err := e.PutBack(); err != nil {
		return err
	}
	old := e.State
	old.Change = nil
	e.at()
	if err := e.save(old); err != nil {
		return err
	}
	e.State = old
	return e.forget()
}

// PutBack is Restore of the files alone: the state still names the change.
func (e *Environment) PutBack() error {
	if e.State.Change == nil {
		return nil
	}
	var err error
	if e.State.Change.Phase == phaseConf {
		err = e.foldersBack()
	}
	return errors.Join(err, written(e.point(e.State.Current))) // each is tried, and both again at the next start
}

// LeadsBack says whether the link leads to the release that ran before an unfinished change.
func (e *Environment) LeadsBack() bool { return e.pointsAt(e.State.Current) }

// Restored says whether the link and odoo.conf are as before an unfinished change, whether or not the state says so.
func (e *Environment) Restored() bool {
	if !e.pointsAt(e.State.Current) {
		return false
	}
	if e.State.Change == nil || e.State.Change.Phase != phaseConf {
		return true
	}
	c, text, err := e.foldersBefore()
	if err != nil {
		return false
	}
	defer c.Close()
	return bytes.Equal(text, c.text)
}

// point moves the link in one step; for nil it takes the link away. The link is relative, so it is right inside a
// container too, where the folder has another place.
func (e *Environment) point(to *releases.Record) error {
	if err := e.Folder.Remove(halfLink); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	switch {
	case e.pointsAt(to):
		// It can have been moved just before a power cut: synced below.
	case to == nil:
		if err := e.Folder.Remove(linkName); err != nil {
			return err
		}
	default:
		if err := e.Folder.Symlink(target(to), halfLink); err != nil {
			return err
		}
		e.at()
		if err := e.Folder.Rename(halfLink, linkName); err != nil {
			return errors.Join(err, e.Folder.Remove(halfLink))
		}
	}
	e.at()
	return synced(e.Folder)
}
