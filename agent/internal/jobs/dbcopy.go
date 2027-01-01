package jobs

// The database copy of a deploy with modules: root's side. The unit does the work as Odoo's user, so root writes
// down what was asked before it starts it, and sees for itself before it believes "done". Root never connects to a
// client's database: it asks PostgreSQL's catalogue, as the user PostgreSQL runs as.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// copyUnitName is named after the environment's number. It begins with "try-", which the installer passes over when
// it sets an older SHISO aside.
func copyUnitName(environment int64) string {
	return "shiso-job-try-copy-e" + strconv.FormatInt(environment, 10)
}

// dropMinutes are those for each database when copies are dropped.
const dropMinutes = 5

// copyWords are what the unit may answer beside "done"; anything else counts as copyFailed.
var copyWords = []string{"database_in_use", "copy_not_equal", "copy_in_the_way", "database_unclear", "no_right_to_copy",
	"not_dropped", "time_limit", copyFailed}

const (
	copyFailed  = "copy_failed"
	cannotJudge = "cannot_judge"
)

// RunTryCopy is `job run try-copy`: the body of the unit, which runs as Odoo's user with the service's settings.
func RunTryCopy(args []string, out io.Writer) int { return here.runTryCopy(args, out) }

func (s server) runTryCopy(args []string, out io.Writer) int {
	f, ok := s.factsFor(args, out)
	if !ok {
		return 2
	}
	return f.RunCopy(os.Getenv("CREDENTIALS_DIRECTORY"))
}

// readCopies is copies.json of the environment; found is false when there is none. With an error it is empty: a
// record that cannot be believed names nothing.
func (s server) readCopies(l List) (c deploy.Copies, found bool, err error) {
	raw, err := s.readOwn(filepath.Join(l.stateFolder(), deploy.CopiesFile))
	if errors.Is(err, fs.ErrNotExist) {
		return c, false, nil
	}
	if err == nil {
		c, err = deploy.ParseCopies(raw, l.Environment)
	}
	return c, err == nil, err
}

// withoutCopies leaves out, of the databases of the list's own PostgreSQL, those that copies.json names: a copy
// belongs to the role like the database itself. Those names are ours, and no others; a record that cannot be
// believed holds none.
func (s server) withoutCopies(l List, all []databaseOf) []databaseOf {
	copies, _, _ := s.readCopies(l)
	return slices.DeleteFunc(all, func(d databaseOf) bool { return copies.Holds(d.name) })
}

// records are the files of the environment that only root writes. The lock of the environment is the caller's.
func (s server) records(l List) (*deploy.Environment, error) {
	root, err := os.OpenRoot(s.at(l.stateFolder()))
	if err != nil {
		return nil, err
	}
	return &deploy.Environment{Records: root, UID: s.uid, Now: s.now}, nil
}

// databaseNow is what PostgreSQL holds of one database.
type databaseNow struct {
	owner  string
	open   bool // takes connections
	broken bool // what an interrupted DROP DATABASE leaves
}

// held is what root itself sees. seen is false for a PostgreSQL on another server, which root cannot ask.
func (s server) held(ctx context.Context, l List) (there map[string]databaseNow, seen bool, err error) {
	if !filepath.IsAbs(l.Socket) {
		return nil, false, nil
	}
	ctx, cancel := context.WithTimeout(ctx, s.limit)
	defer cancel()
	who, err := s.account(ctx, l.User)
	if err != nil {
		return nil, true, err
	}
	if !account.MatchString(l.Role) { // it goes into a question to PostgreSQL
		return nil, true, errors.New("the role cannot be asked about")
	}
	pg, err := s.databasesOf(ctx, l.database(), who)
	if err != nil || !pg.found {
		return nil, true, errors.Join(errors.New("PostgreSQL gave no answer about the role"), err)
	}
	there = map[string]databaseNow{}
	for _, d := range pg.databases {
		there[d.name] = databaseNow{owner: d.owner, open: slices.ContainsFunc(pg.doors, func(o doorOf) bool { return o.name == d.name }),
			broken: slices.Contains(pg.broken, d.name)}
	}
	return there, true, nil
}

// tell writes into the journal what root found of one database. It writes nothing when root could not look.
func tell(there map[string]databaseNow, d deploy.CopyNames) {
	if there == nil {
		return
	}
	var found []string
	for _, name := range []string{d.Name, d.Copy, d.Old} {
		now, ok := there[name]
		state := "closed"
		switch {
		case !ok:
			found = append(found, fmt.Sprintf("%q not there", name))
			continue
		case now.broken:
			state = "broken"
		case now.open:
			state = "open"
		}
		found = append(found, fmt.Sprintf("%q %s, owner %q", name, state, now.owner))
	}
	fmt.Fprintln(os.Stderr, "database copy:", strings.Join(found, "; "))
}

// recordOf is copies.json for this order. The copies of another order are left for whoever decides about them.
func (s server) recordOf(l List, order string) (record deploy.Copies, found bool, word string) {
	record, found, err := s.readCopies(l)
	switch {
	case err != nil:
		return record, false, "bad_state"
	case found && record.Order != order:
		return record, false, "copy_kept"
	}
	return record, found, ""
}

// copyRun has the unit do one verb for these databases, and returns "" for done, else one word and the database.
func (s server) copyRun(ctx context.Context, e *deploy.Environment, l List, order deploy.CopyOrder) (word, database string) {
	if err := e.WriteCopyOrder(order); err != nil {
		return recordWord(err), ""
	}
	// What stays behind after a failed removal is written over by the next run.
	defer func() { _ = e.RemoveCopyOrder() }()
	ctx, cancel := context.WithTimeout(ctx, time.Duration(len(order.Databases)*order.Minutes)*time.Minute+time.Minute)
	defer cancel()
	text, ran := s.ranUnit(ctx, copyUnitName(l.Environment)+".service")
	if ctx.Err() != nil {
		return "time_limit", ""
	}
	answer := deploy.Gather{}
	for _, line := range strings.Split(text, "\n") {
		if !strings.HasPrefix(line, "{") {
			continue
		}
		ended, err := answer.Add(line)
		if err != nil {
			var failed deploy.Failed
			if errors.As(err, &failed) && slices.Contains(copyWords, string(failed)) {
				return string(failed), ""
			}
			return copyFailed, ""
		}
		if !ended {
			continue
		}
		result := answer.Result["result"]
		if ran == nil && slices.Equal(result, []string{"done"}) {
			return "", ""
		}
		if len(result) != 1 || !slices.Contains(copyWords, result[0]) {
			return copyFailed, ""
		}
		if n := answer.Result["database"]; len(n) == 1 {
			if i, err := strconv.Atoi(n[0]); err == nil && i >= 0 && i < len(order.Databases) {
				database = order.Databases[i].Name
			}
		}
		return result[0], database
	}
	return copyFailed, ""
}

// copyDatabases copies every database of the list, while Odoo is stopped. order is the hash of the signed order,
// minutes what it allows for each database. "" is done.
func (s server) copyDatabases(ctx context.Context, l List, order string, minutes int) (word, database string) {
	switch _, found, err := s.readCopies(l); {
	case err != nil:
		return "bad_state", ""
	case found:
		return "copy_kept", "" // never written over
	}
	record := deploy.Copies{Version: 1, Order: order}
	for i, name := range l.Databases {
		record.Databases = append(record.Databases, deploy.Copied{CopyNames: deploy.NamesFor(l.Environment, i, name)})
	}
	// A database with a name of ours that no record holds is somebody's: it is never written into one.
	if _, err := deploy.ParseCopies([]byte(record.Text()), l.Environment); err != nil {
		return "copy_in_the_way", ""
	}
	there, seen, err := s.held(ctx, l)
	if err != nil {
		return cannotJudge, ""
	}
	for _, d := range record.Databases {
		_, copied := there[d.Copy]
		if _, old := there[d.Old]; copied || old {
			return "copy_in_the_way", d.Name
		}
		// A database that takes no connections would never let its copy be dropped.
		if seen && !there[d.Name].open {
			tell(there, d.CopyNames)
			return "database_unclear", d.Name
		}
	}
	e, err := s.records(l)
	if err != nil {
		return "bad_state", ""
	}
	defer e.Records.Close()
	// Where root cannot look, the unit does, before a record names a database: the record is what is later dropped.
	if !seen {
		if word, database = s.copyRun(ctx, e, l, record.Ask(deploy.LookVerb, minutes)); word != "" {
			return word, database
		}
	}
	if err := e.WriteCopies(record); err != nil {
		return recordWord(err), ""
	}
	if word, database = s.copyRun(ctx, e, l, record.Ask(deploy.CopyVerb, minutes)); word != "" || !seen {
		return word, database
	}
	if there, _, err = s.held(ctx, l); err != nil {
		return cannotJudge, ""
	}
	for _, d := range record.Databases {
		original, ok := there[d.Name]
		copied, made := there[d.Copy]
		if !ok || !made || copied.open || copied.broken || copied.owner != original.owner {
			return "copy_not_equal", d.Name
		}
	}
	return "", ""
}

// putDatabasesBack puts back what the record holds, not what the list says today. Nothing is dropped here: the record
// stays, and root marks in it each database that it saw back. order is the one that the copies were made for.
func (s server) putDatabasesBack(ctx context.Context, l List, order string, minutes int) (word, database string) {
	record, found, word := s.recordOf(l, order)
	switch {
	case word != "":
		return word, ""
	case !found:
		return "no_copy", ""
	}
	// Looked at before the unit starts: it cannot tell a database that is back from one whose copy was lost.
	there, seen, err := s.held(ctx, l)
	if err != nil {
		return cannotJudge, ""
	}
	for _, d := range record.Databases {
		_, copied := there[d.Copy]
		if _, old := there[d.Old]; seen && !d.Back && !copied && !old {
			tell(there, d.CopyNames)
			return "database_unclear", d.Name
		}
	}
	e, err := s.records(l)
	if err != nil {
		return "bad_state", ""
	}
	defer e.Records.Close()
	word, database = s.copyRun(ctx, e, l, record.Ask(deploy.PutBackVerb, minutes))
	// Opening Odoo on the unit's word alone would open it on half a database. Root looks also when the unit failed or
	// its time is up: a database that is back by then is marked.
	if there, seen, err = s.held(context.WithoutCancel(ctx), l); err != nil {
		if word == "" {
			return cannotJudge, ""
		}
		return word, database
	}
	marked := false
	for i, d := range record.Databases {
		now, ok := there[d.Name]
		_, copied := there[d.Copy]
		old, kept := there[d.Old]
		// Only an exchange leaves the old one beside the database and no copy. Once marked, the old one may be gone.
		back := ok && now.open && !copied && (d.Back || kept && old.owner == now.owner)
		if !seen {
			back = word == "" // a server elsewhere: the unit's word has to do
		}
		switch {
		case back && !d.Back:
			record.Databases[i].Back, marked = true, true
		case !back && word == "":
			tell(there, d.CopyNames)
			word, database = "database_unclear", d.Name
		}
	}
	if marked {
		if err := e.WriteCopies(record); err != nil {
			return recordWord(err), ""
		}
	}
	return word, database
}

// dropCopies drops the copies and old databases of the record, and takes the record away once none is left. With no
// record there is nothing to do. order is the one that the copies were made for, and wentBack says that this drop
// ends a way back. Only the caller knows that: a finished deploy and a way back that never began look the same. It
// starts nothing on a way back before every database is marked, nor while a database is not there and open, or has
// an old one that root has not marked: what would be dropped can be all that is left of it.
func (s server) dropCopies(ctx context.Context, l List, order string, wentBack bool) (word, database string) {
	record, found, word := s.recordOf(l, order)
	if word != "" || !found {
		return word, ""
	}
	// Before root looks: this holds for a server elsewhere too.
	if i := slices.IndexFunc(record.Databases, func(d deploy.Copied) bool { return !d.Back }); wentBack && i >= 0 {
		there, _, _ := s.held(ctx, l)
		tell(there, record.Databases[i].CopyNames)
		return "database_unclear", record.Databases[i].Name
	}
	there, seen, err := s.held(ctx, l)
	if err != nil {
		return cannotJudge, ""
	}
	for _, d := range record.Databases {
		// A broken database takes no connections, so it is not "open" either.
		if _, old := there[d.Old]; seen && (!there[d.Name].open || old && !d.Back) {
			tell(there, d.CopyNames)
			return "database_unclear", d.Name
		}
	}
	e, err := s.records(l)
	if err != nil {
		return "bad_state", ""
	}
	defer e.Records.Close()
	if word, database = s.copyRun(ctx, e, l, record.Ask(deploy.DropVerb, dropMinutes)); word != "" {
		return word, database
	}
	if there, _, err = s.held(ctx, l); err != nil {
		return cannotJudge, ""
	}
	for _, d := range record.Databases {
		_, copied := there[d.Copy]
		if _, old := there[d.Old]; copied || old {
			return "not_dropped", d.Name
		}
	}
	if err := e.RemoveCopies(); err != nil {
		return recordWord(err), ""
	}
	return "", ""
}
