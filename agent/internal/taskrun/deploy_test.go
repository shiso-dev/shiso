package taskrun

import (
	"testing"
	"time"
)

func TestADeployCheckIsAnObservationOfADeployUnit(t *testing.T) {
	check, ok := Registry()["core.deploy.check"]
	if !ok || check.Mutation || check.Timeout != 90*time.Second || check.Version != 1 {
		t.Fatalf("%v %+v", ok, check)
	}
	if err := check.ValidateArgs(map[string]any{"unit": "shiso-job-deploy-acme.service"}); err != nil {
		t.Error(err)
	}
	for _, args := range []map[string]any{{}, {"unit": 1}, {"unit": "shiso-job-backup-acme.service"}, {"unit": "odoo-17.service"}, {"unit": "shiso-job-deploy-../x.service"},
		{"unit": "shiso-job-deploy-acme.service", "release": "r2"}, {"unit": "shiso-job-deploy-acme"}} {
		if check.ValidateArgs(args) == nil {
			t.Errorf("%v: accepted", args)
		}
	}
	for name := range Registry() { // nothing changes a release before there are signed runs
		if name != "core.deploy.check" && name != "core.deploy.facts" && len(name) > 11 && name[:12] == "core.deploy." {
			t.Errorf("a second type: %s", name)
		}
	}
}
