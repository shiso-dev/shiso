package taskrun

import (
	"context"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// leaky is a helper whose every answer carries a planted secret in places that must never be reported.
type leaky struct{ discover.Reader }

const planted = "PLANTED-taskrun-secret-1d2c3b"

func (leaky) ListUnits(context.Context) (helper.UnitListing, error) {
	return helper.UnitListing{Units: []helper.Unit{{Name: "odoo.service", Load: "loaded", Active: "active", Sub: "running", Description: planted}}, Count: 1}, nil
}
func (leaky) ReadDropIn(context.Context, string, string) ([]byte, error) { return nil, os.ErrNotExist }
func (leaky) SystemdShow(context.Context, string, ...string) (string, error) {
	return "ActiveState=active\nMainPID=4242\nUser=odoo\nFragmentPath=/etc/systemd/system/odoo.service\n", nil
}
func (leaky) ReadFile(context.Context, string) ([]byte, error) {
	return []byte("[options]\ndb_password = " + planted + "\ndb_user = odoo\n"), nil
}
func (leaky) ListDir(context.Context, string) (helper.Listing, error) {
	return helper.Listing{}, &helper.Error{Code: helper.CodeNotFound}
}
func (leaky) DockerGet(context.Context, string) (int, []byte, error) {
	return 0, nil, &helper.Error{Code: helper.CodeUnavailable}
}

var discoveryTypes = []string{"discover.systemd", "discover.compose", "discover.odoo_files", "discover.edge"}

func TestTheDiscoveryTypesAreObservationsThatTakeNoArguments(t *testing.T) {
	for _, name := range discoveryTypes {
		ty, ok := Registry()[name]
		if !ok || ty.Mutation || ty.Version != 1 {
			t.Fatalf("%s: registered=%v %+v", name, ok, ty)
		}
		if ty.ValidateArgs(map[string]any{"x": int64(1)}) == nil || ty.ValidateArgs(map[string]any{}) != nil {
			t.Errorf("%s must take no arguments", name)
		}
	}
}

func TestADiscoveryTaskRunsWithoutALeaseAndJournalsNoSecret(t *testing.T) {
	old := discoverEnv
	defer func() { discoverEnv = old }()
	discoverEnv = func() discover.Env {
		return discover.Env{H: leaky{}, Cmdline: func(int64) ([]byte, error) {
			return []byte("/usr/bin/odoo\x00-c\x00/etc/odoo/odoo.conf\x00--db_password=" + planted + "\x00"), nil
		}}
	}
	r := newRig(t)
	for i, name := range discoveryTypes {
		r.handle(opts{n: i + 1, typ: name, args: map[string]any{}, gen: 0})
		e := r.settled(i + 1)
		want(t, r.states(i+1), "accepted", "started", "succeeded")
		if out := string(e.Transitions[2].Output); strings.Contains(out, planted) || !strings.Contains(out, `"probes"`) {
			t.Errorf("%s: output %.300s", name, out)
		}
	}
	if g, _ := r.j.MaxGeneration("host:1"); g != 0 {
		t.Fatalf("an observation does not touch the maximum: %d", g)
	}
	raw, err := readFile(r.dir + "/journal.db")
	if err != nil || strings.Contains(string(raw), planted) {
		t.Fatalf("the journal file holds the planted secret (or cannot be read: %v)", err)
	}
}

func readFile(p string) ([]byte, error) { return os.ReadFile(p) }
