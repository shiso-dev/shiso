package jobs

// The exception of the server's administrator: what the code of one environment may reach although it is no Odoo's.
// Only root on the server makes, changes or takes it: no order of SHISO's can.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"
)

// reach is the file of one exception. Every field is always written.
type reach struct {
	Version     int       `json:"version"`
	Environment int64     `json:"environment"`
	Service     string    `json:"service"`
	User        string    `json:"user"`
	Findings    []finding `json:"findings"`
	Since       string    `json:"since"`
}

func reachPath(environment int64) string {
	return fmt.Sprintf("%s/reach-%d.json", listDir, environment)
}

func (r reach) text() string {
	b, _ := json.Marshal(r) // strings, numbers and lists of them always marshal
	return string(b) + "\n"
}

// unnamed: there are more of them than a look names, so nobody can read them and say yes.
func (f finding) unnamed() bool { return strings.HasPrefix(f.Unclear, "many-") }

// unbounded: what nobody could look at is not one database, so more can come into reach behind it.
func (f finding) unbounded() bool {
	return f.Unclear != "" && f.Unclear != "database" && f.Unclear != "open" && !strings.HasPrefix(f.Unclear, "foreign ")
}

// covers: the finding is one of those that he read, or he read that a superuser reaches all of this PostgreSQL. A
// PostgreSQL that moved is another server, so nothing of the file names it.
func (r reach) covers(f finding) bool {
	if f.unnamed() {
		return false
	}
	return slices.Contains(r.Findings, f) ||
		slices.ContainsFunc(r.Findings, func(o finding) bool { return o.Superuser && o.Server == f.Server })
}

// readReach answers only for a file that nobody but root can have written, and that is exactly what the command writes.
func (s server) readReach(environment int64) (reach, error) {
	raw, err := s.readOwn(reachPath(environment))
	if err != nil {
		return reach{}, err
	}
	var r reach
	if json.Unmarshal(raw, &r) != nil || !bytes.Equal([]byte(r.text()), raw) || r.Version != 1 || r.Environment != environment {
		return reach{}, fmt.Errorf("%s is not an exception that this version of the agent wrote: take it away with: sudo shiso-agent job remove databases --environment %d", reachPath(environment), environment)
	}
	return r, nil
}

func takeBack(environment int64) string {
	return fmt.Sprintf("sudo shiso-agent job remove databases --environment %d", environment)
}

// databasesCommand is `job allow databases` and `job remove databases`.
func (s server) databasesCommand(ctx context.Context, verb string, args []string, in io.Reader, out io.Writer) error {
	var environment, unit string
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&environment, "environment", "", "")
	if verb == "allow" {
		f.StringVar(&unit, "unit", "", "")
	}
	if err := f.Parse(args); err != nil || f.NArg() > 0 {
		return errors.New(usage)
	}
	if !environmentID.MatchString(environment) {
		return fmt.Errorf("--environment %q is not the number of an environment in SHISO", environment)
	}
	id, _ := strconv.ParseInt(environment, 10, 64) // at most 16 digits
	before := s.see(reachPath(id))
	if verb == "remove" {
		return s.removeReach(id, before, in, out)
	}
	if err := s.needsYes(); err != nil {
		return err
	}
	l, err := s.listFor(id, unit)
	if err != nil {
		return err
	}
	now, found, err := s.inTheWay(ctx, l)
	if err != nil {
		return err
	}
	if len(found) == 0 {
		_, err := fmt.Fprintf(out, "Nothing is in the way of environment %d that is not allowed already: nothing changes.\n", id)
		return err
	}
	if at := slices.IndexFunc(found, func(r reached) bool { return r.beyond.unnamed() }); at >= 0 {
		return fmt.Errorf("no yes can be given: %s. Close some of them first", found[at].text)
	}
	e := reach{Version: 1, Environment: id, Service: now.Service, User: now.User, Findings: findings(found), Since: s.now().UTC().Format(time.RFC3339)}
	e.print(out, found)
	whole, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer whole.Close()
	// The question may have waited for hours: only what he read is allowed.
	again, found, err := s.inTheWay(ctx, l)
	if err != nil {
		return err
	}
	if again.User != e.User || len(found) == 0 || !slices.Equal(findings(found), e.Findings) {
		return errors.New("something changed while you were asked, and nothing was written. Run the command again")
	}
	if err := s.ownFolder(listDir, strconv.Itoa(s.uid), strconv.Itoa(s.gid), 0o755); err != nil {
		return err
	}
	if err := replaceFile(s.at(reachPath(id)), e.text()); err != nil {
		return err
	}
	_, err = fmt.Fprintf(out, "\nAllowed. To take it back: %s\n", takeBack(id))
	return err
}

// listFor is what a look at an environment starts from: its list, or before the first setup the named service.
func (s server) listFor(environment int64, unit string) (List, error) {
	lists, err := s.lists()
	if err != nil {
		return List{}, err
	}
	for _, l := range lists {
		if l.Environment == environment && (unit == "" || unit == l.systemd()) {
			l.Socket, l.Port = "", 0 // whichever PostgreSQL it uses now is the one that is looked at
			return l, nil
		}
	}
	if !ownService(unit) {
		return List{}, fmt.Errorf("--unit %q: name the Odoo service of environment %d, which is not set up here yet", unit, environment)
	}
	return List{Version: 1, Environment: environment, Service: "systemd:" + unit, Also: []string{}}, nil
}

// inTheWay is what a deploy to this environment is refused for now and no exception covers. It also gives the list as
// the look filled it in.
func (s server) inTheWay(ctx context.Context, l List) (List, []reached, error) {
	_, err := s.judge(ctx, &l)
	var u unreachable
	if errors.As(err, &u) {
		return l, u.found, nil
	}
	return l, nil, err
}

func (e reach) print(out io.Writer, found []reached) {
	fmt.Fprintf(out, "The code of environment %d (%s) can reach what belongs to no Odoo, or nobody can see what it reaches:\n", e.Environment, strings.TrimPrefix(e.Service, "systemd:"))
	for _, r := range found {
		fmt.Fprintf(out, "  - %s\n", plain(r.text))
		if lines := linesFor([]reached{r}); lines != "" {
			fmt.Fprintf(out, "    %s\n", strings.ReplaceAll(lines, "\n", "\n    "))
		}
	}
	var names []string
	for _, f := range e.Findings {
		if f.Database != "" {
			called, _ := calledLike(f.Database)
			names = append(names, called)
		}
	}
	what := "what stands above"
	if len(names) > 0 {
		what = strings.Join(slices.Compact(names), ", ") + " and whatever else stands above"
	}
	fmt.Fprintf(out, "\nWith your yes SHISO may deploy here all the same. Whoever takes over SHISO can then read and change %s.\n", what)
	super := slices.ContainsFunc(e.Findings, func(f finding) bool { return f.Superuser })
	unseen := slices.ContainsFunc(e.Findings, finding.unbounded)
	if super {
		fmt.Fprintln(out, "A role here is a superuser: your yes covers that whole PostgreSQL, now and later, and the programs of its user.")
	}
	if unseen {
		fmt.Fprintln(out, "Where nobody can say who may log in, or what is there, your yes covers whatever that allows, now and later.")
	}
	if !super && !unseen {
		fmt.Fprintln(out, "If one more database comes into reach, SHISO is refused again.")
	}
	fmt.Fprintln(out, "Better is to close it. Then this yes is not needed.")
}

func (s server) removeReach(environment int64, before seen, in io.Reader, out io.Writer) error {
	path := reachPath(environment)
	if _, err := os.Lstat(s.at(path)); errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("there is no exception for environment %d", environment)
	}
	fmt.Fprintf(out, "SHISO is refused again where the code of environment %d can reach what belongs to no Odoo.\n", environment)
	whole, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer whole.Close()
	return os.RemoveAll(s.at(path)) // of a link it takes the link
}
