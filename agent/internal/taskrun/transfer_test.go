package taskrun

import "testing"

func TestATransferTaskTakesNothingElse(t *testing.T) {
	start := Registry()["core.transfer.test"]
	unit := "shiso-job-transfer-e7.service"
	for _, ok := range []map[string]any{{"unit": unit, "kind": "s3"}, {"unit": unit, "kind": "local", "folder": "/srv/backups"}} {
		if err := start.ValidateArgs(ok); err != nil {
			t.Error(ok, err)
		}
	}
	for _, bad := range []map[string]any{
		{}, {"unit": unit}, {"unit": "odoo.service", "kind": "s3"}, {"unit": "shiso-job-backup-e7.service", "kind": "s3"},
		{"unit": unit, "kind": "ftp"}, {"unit": unit, "kind": "s3", "folder": "/srv"}, {"unit": unit, "kind": "local"},
		{"unit": unit, "kind": "local", "folder": "/srv/../etc"}, {"unit": unit, "kind": "s3", "endpoint": "https://example.com"},
	} {
		if start.ValidateArgs(bad) == nil {
			t.Error("accepted", bad)
		}
	}
	if !start.Mutation || Registry()["core.transfer.status"].Mutation {
		t.Error("the start changes, the question reads")
	}
}
