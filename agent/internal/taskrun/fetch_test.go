package taskrun

import (
	"fmt"
	"maps"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
)

func TestFetchTasks(t *testing.T) {
	start, status := Registry()["core.fetch.start"], Registry()["core.fetch.status"]
	if !start.Mutation || status.Mutation || start.Version != 1 || status.Version != 1 || start.Timeout <= fetchWait {
		t.Fatalf("%+v %+v", start, status)
	}
	good := map[string]any{"unit": "shiso-job-fetch-acme.service", "repository": "git@h:a.git", "branch": "main", "commit": strings.Repeat("a", 40),
		"repositories": []any{"git@h:a.git", "https://h/b"}, "gigabytes": int64(5), "minutes": int64(30)}
	if err := start.ValidateArgs(good); err != nil {
		t.Fatal(err)
	}
	if start.Timeout > LongestTimeout(map[string]Type{"x": serviceType("start")}) || status.Timeout > start.Timeout {
		t.Error("the agent would wait longer for its tasks when it stops")
	}
	// As it comes from SHISO, and as long as it can be.
	long := maps.Clone(good)
	var addresses []any
	for i := range 16 {
		addresses = append(addresses, fmt.Sprintf("git@%s:%02d%s.git", strings.Repeat("h", 63)+".example.com", i, strings.Repeat("p", 490)))
	}
	long["repository"], long["repositories"] = addresses[15], addresses
	env, err := ParseEnvelope(opts{n: 1, typ: "core.fetch.start", args: long, resource: "environment:12", gen: 1}.envelope())
	if err != nil || start.ValidateArgs(env.Args) != nil {
		t.Fatalf("%v %v", err, start.ValidateArgs(env.Args))
	}
	if r, err := fetchRequest(env.Args, env.Resource); err != nil || len(r.Repositories) != 16 || len(fetch.KeyNames(r.Repositories)) != 16 || r.Environment != 12 {
		t.Errorf("%+v %v", r, err)
	}
	r, err := fetchRequest(good, "environment:12")
	if err != nil || r.Environment != 12 || len(r.Repositories) != 2 || r.Minutes != 30 || r.Gigabytes != 5 {
		t.Errorf("%+v %v", r, err)
	}
	for name, values := range map[string][]any{
		"unit":       {"shiso-job-deploy-acme.service", "shiso-job-fetch-../x.service", "shiso-job-fetch-acme.service\n", 1, nil},
		"repository": {"", "ext::sh -c true", "ssh://h/a.git", 1}, "branch": {"refs/pull/1/head", "../x", "-x", "", 1}, "commit": {"main", "", strings.Repeat("a", 41), 1},
		"repositories": {[]any{}, "git@h:a.git", []any{1}, []any{"git@h:a.git", "git@h:a.git"}}, "gigabytes": {int64(0), "5"}, "minutes": {int64(-1), nil}, "environment": {int64(3)}, "key": {"x"},
	} {
		for _, v := range values {
			args := maps.Clone(good)
			args[name] = v
			if start.ValidateArgs(args) == nil {
				t.Errorf("%s = %v was accepted", name, v)
			}
		}
		args := maps.Clone(good)
		if delete(args, name); len(args) < len(good) && start.ValidateArgs(args) == nil {
			t.Errorf("without %s it was accepted", name)
		}
	}
	for _, resource := range []string{"", "host:1", "environment:", "environment:0", "environment:1.x", "service:1.odoo.service", "environment:99999999999999999999"} {
		if _, err := start.Run(t.Context(), RunContext{Args: good, Resource: resource}); err == nil || !strings.Contains(err.Error(), "resource") {
			t.Errorf("%q: %v", resource, err)
		}
	}
	ask := map[string]any{"unit": good["unit"], "invocation_id": strings.Repeat("a", 32), "cursor": "s=1;i=2"}
	if err := status.ValidateArgs(ask); err != nil {
		t.Error(err)
	}
	for name, v := range map[string]any{"unit": "shiso-job-backup-acme.service", "invocation_id": "../x", "cursor": "-x", "more": "x"} {
		args := maps.Clone(ask)
		args[name] = v
		if status.ValidateArgs(args) == nil {
			t.Errorf("%s = %v was accepted", name, v)
		}
	}
}
