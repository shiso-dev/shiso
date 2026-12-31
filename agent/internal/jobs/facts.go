package jobs

import (
	"flag"
	"io"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// factsLimit ends the questions to Odoo: the task that waits for the answer ends after 90 seconds.
const factsLimit = 45 * time.Second

// factsName is named after the environment's number, as the fetch job is.
func factsName(environment int64) string {
	return "shiso-job-facts-e" + strconv.FormatInt(environment, 10)
}

var factsUnit = regexp.MustCompile(`^shiso-job-facts-e[1-9][0-9]{0,18}\.service$`)

// IsFactsUnit: the exact name of a facts job's unit. Nobody allows one by itself: it comes with the deploys.
func IsFactsUnit(unit string) bool { return factsUnit.MatchString(unit) }

// RunFacts is `job run facts`: the body of the unit, which runs as Odoo's user with the service's settings.
func RunFacts(args []string, out io.Writer) int { return here.runFacts(args, out) }

// runFacts has no list of its own: it reads that of the deploys, which only root can write.
func (s server) runFacts(args []string, out io.Writer) int {
	f, ok := s.factsFor(args, out)
	if !ok {
		return 2
	}
	folder, err := s.openOwn(RequestFolder(factsName(f.Environment)), false)
	if err != nil {
		deploy.Output{W: out}.Fail("bad_request")
		return 1
	}
	defer folder.Close()
	f.Request = folder
	return f.Run()
}

// factsFor is what the start line of a unit and the list of the deploys say; false for a line that is not ours.
func (s server) factsFor(args []string, out io.Writer) (deploy.Facts, bool) {
	var name, python, odoo, addonsPath, dataDir, addresses string
	var environment int64
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.Int64Var(&environment, "environment", 0, "")
	f.StringVar(&name, "name", "", "")
	f.StringVar(&python, "python", "", "")
	f.StringVar(&odoo, "odoo", "", "")
	f.StringVar(&addonsPath, "addons-path", "", "")
	f.StringVar(&dataDir, "data-dir", "", "")
	f.StringVar(&addresses, "database-addresses", "", "")
	if f.Parse(args) != nil || f.NArg() > 0 || environment < 1 || !jobName.MatchString(name) || python == "" || odoo == "" {
		return deploy.Facts{}, false
	}
	l, err := s.readList(name)
	broken := ""
	if err != nil || l.Environment != environment {
		broken = "bad_list"
	}
	return deploy.Facts{Environment: environment, Databases: l.Databases, Conf: l.Conf, Socket: l.Socket, Port: l.Port, Role: l.Role,
		Python: python, Odoo: odoo, AddonsPath: addonsPath, DataDir: dataDir,
		Addresses: strings.FieldsFunc(addresses, func(r rune) bool { return r == ',' }), Broken: broken, Limit: factsLimit, Out: out}, true
}
