package taskrun

import (
	"testing"
	"time"
)

func TestReadingTheFactsIsAnObservationOfAFactsUnit(t *testing.T) {
	facts, ok := Registry()["core.deploy.facts"]
	if !ok || facts.Mutation || facts.Timeout != 90*time.Second || facts.Version != 1 {
		t.Fatalf("%v %+v", ok, facts)
	}
	unit := "shiso-job-facts-e41.service"
	for _, args := range []map[string]any{{"unit": unit, "question": "modules"}, {"unit": unit, "question": "own_modules", "from": "web"}, {"unit": unit, "question": "modules", "from": "prod/web"}} {
		if err := facts.ValidateArgs(args); err != nil {
			t.Error(args, err)
		}
	}
	for _, args := range []map[string]any{{}, {"unit": unit}, {"question": "modules"}, {"unit": "shiso-job-deploy-acme.service", "question": "modules"},
		{"unit": "shiso-job-facts-acme.service", "question": "modules"}, {"unit": "shiso-job-facts-e0.service", "question": "modules"}, {"unit": unit, "question": "passwords"},
		{"unit": unit, "question": "modules", "from": 1}, {"unit": unit, "question": "modules", "from": "a b"}, {"unit": unit, "question": "modules", "database": "x"}} {
		if facts.ValidateArgs(args) == nil {
			t.Errorf("%v: accepted", args)
		}
	}
}
