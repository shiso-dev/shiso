package taskrun

import (
	"maps"
	"strings"
	"testing"
)

func TestASendTakesOnlyItsArgumentsOfOneEnvironment(t *testing.T) {
	good := map[string]any{"unit": "shiso-job-transfer-e7.service", "kind": "s3", "backup_unit": "shiso-job-backup-e7-d1.service",
		"backup": "20261223T101634Z-cgkwdxpx", "manifest": strings.Repeat("a", 64),
		"store": "shiso-1/k3f9a2c1/e7/9b0c1d2e3f405162/all", "new": true, "limit_kbs": float64(500)}
	if err := transferSend().ValidateArgs(good); err != nil {
		t.Fatal(err)
	}
	for name, value := range map[string]any{
		"backup_unit": "shiso-job-backup-e8-d1.service", "store": "shiso-1/k3f9a2c1/e8/9b0c1d2e3f405162/all",
		"backup": "../x", "new": false, "limit_kbs": 1.5, "password": "x", "unit": "odoo.service",
	} {
		args := maps.Clone(good)
		args[name] = value
		if transferSend().ValidateArgs(args) == nil {
			t.Error("taken:", name, value)
		}
	}
}
