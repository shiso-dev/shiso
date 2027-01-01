package jobs

// The private check of a release before a deploy: the unit's body, and how root's job has it run and hears of it.

import (
	"context"
	"errors"
	"flag"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/try"
)

// tryLimit is what the private check may take for each database.
const tryLimit = 10 * time.Minute

// tryName is named after the environment's number, as the facts job is.
func tryName(environment int64) string {
	return "shiso-job-try-e" + strconv.FormatInt(environment, 10)
}

// RunTry is `job run try`: the body of the unit, which runs as Odoo's user with the service's settings.
func RunTry(args []string, out io.Writer) int { return here.runTry(args, out) }

// runTry has no list of its own: it reads that of the deploys, which only root can write.
func (s server) runTry(args []string, out io.Writer) int {
	var name, python, odoo, addonsPath, dataDir string
	var environment int64
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.Int64Var(&environment, "environment", 0, "")
	f.StringVar(&name, "name", "", "")
	f.StringVar(&python, "python", "", "")
	f.StringVar(&odoo, "odoo", "", "")
	f.StringVar(&addonsPath, "addons-path", "", "")
	f.StringVar(&dataDir, "data-dir", "", "")
	if f.Parse(args) != nil || f.NArg() > 0 || environment < 1 || !jobName.MatchString(name) || python == "" || odoo == "" {
		return 2
	}
	l, err := s.readList(name)
	if err != nil || l.Environment != environment {
		deploy.Output{W: out}.Fail("bad_list")
		return 1
	}
	var options []string
	for _, o := range [][2]string{{"--addons-path", addonsPath}, {"--data-dir", dataDir}} {
		if o[1] != "" {
			options = append(options, o[0]+"="+o[1])
		}
	}
	return try.Trial{Databases: l.Databases, Conf: l.Conf, Role: l.Role, Port: l.Port, Python: python, Odoo: odoo, Options: options,
		Current: s.at(l.folder() + "/current"), UID: os.Geteuid(), Limit: tryLimit, FreePort: try.FreePort, Out: out}.Run()
}

// ranUnit has a unit of root's job run to its end, and returns what the journal holds of that run.
func (s server) ranUnit(ctx context.Context, unit string) (journal string, ran error) {
	// A run that an earlier job left would be joined, and it looks at what was there then.
	_, _ = s.systemctl(ctx, "stop", "--", unit)
	// Where the journal ends now; without it an earlier run could be read.
	text, _ := s.run(ctx, 0, "journalctl", "--lines=1", "--show-cursor", "--output=cat")
	at := strings.LastIndex(text, "-- cursor: ") // the message before it can say the same
	if at < 0 {
		return "", errors.New("the journal gives no place to read from")
	}
	cursor := strings.TrimSpace(text[at+len("-- cursor: "):])
	_, ran = s.systemctl(ctx, "start", "--wait", "--", unit)
	if ran != nil || ctx.Err() != nil { // a start that broke off can leave it running
		stopping, stop := context.WithTimeout(context.WithoutCancel(ctx), unitStopLimit)
		defer stop()
		_, _ = s.systemctl(stopping, "stop", "--", unit)
	}
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	_, _ = s.run(ctx, 0, "journalctl", "--sync")
	// --unit, not the unit's own lines alone: systemd 252 and 255 leave out the first match after a cursor that is not one
	// itself. With it the first is what systemd says of the start.
	journal, _ = s.run(ctx, 0, "journalctl", "--after-cursor="+cursor, "--output=cat", "--unit="+unit)
	return journal, ran
}

// trial has the unit of the private check run, and answers "passed" or the one word for why not. Passed needs both a
// unit that ended well and its whole answer: a main process that a signal ends counts for systemd as ended well.
func (s server) trial(ctx context.Context, l List) string {
	text, ran := s.ranUnit(ctx, tryName(l.Environment)+".service")
	if ctx.Err() != nil {
		return "time_limit"
	}
	answer := deploy.Gather{}
	for _, line := range strings.Split(text, "\n") {
		if !strings.HasPrefix(line, "{") {
			continue
		}
		ended, err := answer.Add(line)
		var word deploy.Failed
		switch {
		case errors.As(err, &word):
			if !try.Known(string(word)) {
				return "failed"
			}
			return string(word)
		case err != nil:
			return "failed"
		case ended && ran == nil && slices.Equal(answer.Result["result"], []string{"passed"}):
			return "passed"
		}
	}
	return "failed"
}
