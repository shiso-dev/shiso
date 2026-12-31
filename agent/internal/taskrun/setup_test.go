package taskrun

import (
	"context"
	"strings"
	"testing"
)

func lookArgs() map[string]any {
	return map[string]any{"environment": int64(41), "environment_kind": "staging", "setup": map[string]any{
		"action": "allow", "part": "backup", "control": false, "logs": false, "unit": "odoo.service", "seen": "",
		"backup": map[string]any{"database": "acme", "database_number": int64(7)},
	}}
}

func TestSetupArguments(t *testing.T) {
	look := Registry()["core.setup.look"]
	if err := look.ValidateArgs(lookArgs()); err != nil || look.Mutation {
		t.Fatal(err)
	}
	for name, spoil := range map[string]func(map[string]any){
		"extra":     func(a map[string]any) { a["path"] = "/etc" },
		"in setup":  func(a map[string]any) { a["setup"].(map[string]any)["command"] = "x" },
		"no kind":   func(a map[string]any) { delete(a, "environment_kind") },
		"bad unit":  func(a map[string]any) { a["setup"].(map[string]any)["unit"] = "../x.service" },
		"bad order": func(a map[string]any) { a["environment"] = int64(-1) },
	} {
		args := lookArgs()
		spoil(args)
		if look.ValidateArgs(args) == nil {
			t.Errorf("%s: taken", name)
		}
	}
	apply := Registry()["core.setup.apply"]
	if !apply.Mutation || apply.ValidateArgs(map[string]any{"environment": int64(41)}) != nil ||
		apply.ValidateArgs(map[string]any{"environment": int64(41), "statement": "x"}) == nil {
		t.Error("core.setup.apply: arguments")
	}
}

func TestSetupWithoutAnOrderDoesNothing(t *testing.T) {
	_, err := Registry()["core.setup.apply"].Run(context.Background(), RunContext{
		Args:    map[string]any{"environment": int64(41)},
		Secrets: func(context.Context) (map[string]string, error) { return map[string]string{"signature": "x"}, nil },
	})
	if err == nil || !strings.Contains(err.Error(), "no signed order") {
		t.Fatal(err)
	}
}
