package helper

import (
	"encoding/json"
	"net/http"
	"strings"
	"testing"
)

// labelled is a Docker Engine with one container acme-odoo-1 of the given Compose project.
func labelled(t *testing.T, project string, inspect int) *fakeDocker {
	t.Helper()
	return startFakeDocker(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if strings.HasSuffix(r.URL.Path, "/"+idA+"/json") && inspect != http.StatusOK {
			w.WriteHeader(inspect)
			return
		}
		json.NewEncoder(w).Encode(map[string]any{"Id": idA, "Name": "/acme-odoo-1",
			"Config": map[string]any{"Env": []string{"PASSWORD=hunter2"}, "Labels": map[string]string{"com.docker.compose.project": project}}})
	})
}

// SHISO's own containers are never stopped, even when allow_containers names one: nobody could
// start them again from SHISO. When the label cannot be read, nothing is done.
func TestShisosOwnContainersAreRefusedEvenWhenListed(t *testing.T) {
	for name, f := range map[string]*fakeDocker{"own": labelled(t, "shiso-prod", 200), "unreadable": labelled(t, "acme", 500)} {
		for _, typ := range controlTypes {
			r := ask(server(f.socket, nil, []string{"acme-odoo-1"}), typ, "acme-odoo-1")
			if r.OK || name == "own" && r.Error != CodeRefused || strings.Contains(r.Message, "hunter2") {
				t.Errorf("%s %s: %+v", name, typ, r)
			}
		}
		for _, got := range f.requests() {
			if strings.HasPrefix(got, "POST") {
				t.Errorf("%s: Docker acted: %q", name, got)
			}
		}
	}
	f := labelled(t, "shiso-production-erp", 200) // another project whose name only starts alike
	if r := ask(server(f.socket, nil, []string{"acme-odoo-1"}), TypeDockerStop, "acme-odoo-1"); !r.OK {
		t.Errorf("%+v", r)
	}
}

// The reply names the container that was acted on, so the agent waits for that one.
func TestAControlReplyHoldsTheIDItUsed(t *testing.T) {
	f := startEngine(t, map[string]string{"acme-odoo-1": idA}, noContent)
	for _, typ := range controlTypes {
		if r := ask(server(f.socket, nil, []string{"acme-odoo-1"}), typ, "acme-odoo-1"); !r.OK || string(r.Data) != idA {
			t.Errorf("%s: %+v", typ, r)
		}
	}
}

// A container replaced between the lookup and the action: Docker no longer knows the old ID. The
// helper says so and never tries the new one.
func TestAContainerReplacedBeforeTheActionIsNotFollowed(t *testing.T) {
	names := map[string]string{"acme-odoo-1": idA}
	f := startEngine(t, names, func(w http.ResponseWriter, r *http.Request) {
		namesMu.Lock()
		names["acme-odoo-1"] = idB
		namesMu.Unlock()
		w.WriteHeader(http.StatusNotFound)
	})
	r := ask(server(f.socket, nil, []string{"acme-odoo-1"}), TypeDockerStop, "acme-odoo-1")
	if r.Error != CodeNotFound || !strings.Contains(r.Message, "the container was replaced; ask again") {
		t.Fatalf("%+v", r)
	}
	for _, got := range f.requests() {
		if strings.Contains(got, idB) {
			t.Errorf("the new container got %q", got)
		}
	}
}
