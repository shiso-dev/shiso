package taskrun

import (
	"strings"
	"testing"
)

func TestBackupTasks(t *testing.T) {
	r := Registry()
	for name, mutation := range map[string]bool{"core.backup.start": true, "core.backup.status": false, "core.backup.cancel": true} {
		ty, ok := r[name]
		if !ok || ty.Mutation != mutation || ty.Version != 1 || ty.Timeout > LongestTimeout(map[string]Type{"x": serviceType("start")}) {
			t.Errorf("%s: %+v", name, ty)
		}
	}
	const unit = "shiso-job-backup-acme.service"
	run := strings.Repeat("a", 32)
	good := map[string][]map[string]any{
		"core.backup.start":  {{"unit": unit}},
		"core.backup.status": {{"unit": unit, "invocation_id": run, "cursor": "s=1;i=2"}},
		"core.backup.cancel": {{"unit": unit, "invocation_id": run}},
	}
	for name, list := range good {
		for _, a := range list {
			if err := r[name].ValidateArgs(a); err != nil {
				t.Errorf("%s %v: %v", name, a, err)
			}
			for _, bad := range []map[string]any{{"unit": "odoo.service"}, {"unit": "shiso-job-restore-acme.service"}, {"unit": "shiso-job-backup-../x.service"}, {"unit": 7},
				{"invocation_id": "../x"}, {"cursor": "-x"}, {"cursor": ""}, {"more": "x"}} {
				args := map[string]any{}
				for k, v := range a {
					args[k] = v
				}
				for k, v := range bad {
					args[k] = v
				}
				if r[name].ValidateArgs(args) == nil {
					t.Errorf("%s: %v was accepted", name, args)
				}
			}
			for k := range a {
				args := map[string]any{}
				for other, v := range a {
					if other != k {
						args[other] = v
					}
				}
				if r[name].ValidateArgs(args) == nil {
					t.Errorf("%s without %s was accepted", name, k)
				}
			}
		}
	}
	for name, ok := range map[any]bool{"20261223T101634Z-cgkwdxpx": true, "20261223T101634Z-cgkwdxpx.not-complete": true, "": false, "..": false, "/etc": false,
		"../20261223T101634Z-cgkwdxpx": false, "20261223T101634Z-cgkwdxpx/..": false, "20261223T101634Z-cgkwdxpx\n": false, ".partial-x": false, 7: false} {
		if err := r["core.backup.start"].ValidateArgs(map[string]any{"unit": unit, "remove": name}); (err == nil) != ok {
			t.Errorf("remove %q: %v", name, err)
		}
		if r["core.backup.cancel"].ValidateArgs(map[string]any{"unit": unit, "invocation_id": run, "remove": name}) == nil {
			t.Errorf("cancel took remove %q", name)
		}
	}
	// Any whole number passes here: what is too little is the helper's to say. A refusal here means to
	// SHISO that this agent does not know the argument.
	for _, c := range []struct {
		value any
		ok    bool
	}{{int64(1024), true}, {int64(256), true}, {int64(0), true}, {int64(1_000_000), true}, {"1024", false}, {"infinity", false}, {"50%", false}, {1024.5, false}, {nil, false}, {true, false}} {
		for _, more := range []map[string]any{{}, {"remove": "20261223T101634Z-cgkwdxpx"}} {
			args := map[string]any{"unit": unit, "memory_mb": c.value}
			for k, v := range more {
				args[k] = v
			}
			if err := r["core.backup.start"].ValidateArgs(args); (err == nil) != c.ok {
				t.Errorf("memory_mb %v: %v", c.value, err)
			}
			args["more"] = "x"
			if r["core.backup.start"].ValidateArgs(args) == nil {
				t.Errorf("%v was accepted", args)
			}
		}
	}
	// SHISO holds the lease of the Odoo service, so that nobody restarts it meanwhile.
	for _, resource := range []string{"", "host:1", "service:1", "service:x.odoo.service"} {
		if _, err := r["core.backup.start"].Run(t.Context(), RunContext{Args: good["core.backup.start"][0], Resource: resource}); err == nil || !strings.Contains(err.Error(), "resource") {
			t.Errorf("%q: %v", resource, err)
		}
	}
}
