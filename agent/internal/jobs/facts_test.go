package jobs

// `job run facts`, the reading half of rule S11: it answers for the environment of its unit, from the list of that one.

import (
	"bytes"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

const factsRequests = "/var/lib/shiso-jobs/shiso-job-facts-e41"

func TestFactsAnswersOnlyForTheEnvironmentOfItsList(t *testing.T) {
	w := allowed(t)
	w.write(factsRequests+"/x", "") // the folder is there
	for what, args := range map[string][]string{
		"another environment": {"--environment", "42", "--name", "acme-prod"},
		"an unknown list":     {"--environment", "41", "--name", "other"},
	} {
		folder := "/var/lib/shiso-jobs/shiso-job-facts-e" + args[1]
		w.write(folder+"/"+deploy.RequestFile, deploy.NewFacts(requestID, deploy.Modules, ""))
		var out bytes.Buffer
		code := w.s.runFacts(append(args, "--python", "python3", "--odoo", "/usr/bin/odoo"), &out)
		if code == 0 || !strings.HasSuffix(out.String(), `{"v":1,"event":"failed","error":"bad_list"}`+"\n") {
			t.Errorf("%s: %d %s", what, code, out.String())
		}
	}
	for what, args := range map[string][]string{
		"nothing":        {},
		"no python":      {"--environment", "41", "--name", "acme-prod", "--odoo", "/usr/bin/odoo"},
		"a relative one": {"--environment", "41", "--name", "../x", "--python", "python3", "--odoo", "/usr/bin/odoo"},
	} {
		if code := w.s.runFacts(args, &bytes.Buffer{}); code != 2 {
			t.Errorf("%s: %d", what, code)
		}
	}
}

// There is no `job allow facts`: the setup of the deploys makes the unit, and takes it away.
func TestNobodyAllowsFactsByItself(t *testing.T) {
	for _, kind := range kinds {
		if kind == "facts" {
			t.Error("facts is a kind of job to allow")
		}
	}
}
