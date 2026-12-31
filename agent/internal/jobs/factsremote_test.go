package jobs

// The facts job of an Odoo whose database is on another server, or on TCP only.

import (
	"context"
	"net/netip"
	"strings"
	"testing"
)

const factsRemoteYes = "/etc/shiso-agent/jobs/reach-41.json"

// elsewhere is a ready server whose Odoo has its database on db_host, which the fake name server knows with these.
func elsewhere(t *testing.T, host string, addresses *[]string) *world {
	t.Helper()
	w := readyWorld(t)
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_host = "+host+"\n")
	w.s.lookup = func(_ context.Context, name string) (found []netip.Addr, _ error) {
		if name != "db.example.com" {
			t.Errorf("asked for %q", name)
		}
		for _, a := range *addresses {
			found = append(found, netip.MustParseAddr(a))
		}
		return found, nil
	}
	return w
}

func TestTheFactsUnitReachesOnlyTheAddressesOfTheDatabaseServer(t *testing.T) {
	addresses := []string{"10.0.0.6", "::ffff:10.0.0.5", "10.0.0.6"}
	w := elsewhere(t, "db.example.com", &addresses)
	w.refuses("no yes yet", "job allow databases --environment 41", argsOf())
	out := w.excuse()
	if !strings.Contains(out, "may then reach db.example.com at 10.0.0.5, 10.0.0.6 only") {
		t.Errorf("the addresses are not said before the yes:\n%s", out)
	}
	// The setup job has no name server: it takes what the yes has.
	w.s.lookup = func(context.Context, string) ([]netip.Addr, error) {
		t.Error("the setup asked a name server")
		return nil, nil
	}
	w.mustAllow(argsOf())
	unit := w.read(factsFile41)
	lines(t, unit, true, " --database-addresses 10.0.0.5,10.0.0.6\n", "\nIPAddressDeny=any\nIPAddressAllow=10.0.0.5 10.0.0.6\nRestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n")
	lines(t, unit, false, "PrivateNetwork", "db.example.com", "BindReadOnlyPaths", "/run/systemd/resolve")
}

func TestAnAddressAsDbHostNeedsNoNameServer(t *testing.T) {
	w := elsewhere(t, "192.0.2.7", &[]string{})
	w.excuse()
	w.mustAllow(argsOf())
	lines(t, w.read(factsFile41), true, " --database-addresses 192.0.2.7\n", "\nIPAddressAllow=192.0.2.7\n")
}

// The way out where the name has another address: the administrator says yes again.
func TestSayingYesAgainTakesTheNewAddress(t *testing.T) {
	addresses := []string{"10.0.0.5"}
	w := elsewhere(t, "db.example.com", &addresses)
	w.excuse()
	w.mustAllow(argsOf())
	if out := w.excuse(); !strings.Contains(out, "nothing changes") {
		t.Errorf("the same address:\n%s", out)
	}
	addresses = []string{"10.0.0.9"}
	before := w.read(factsRemoteYes)
	if out, err := w.databases("no", "allow", "--environment", "41", "--unit", odoo); err == nil || w.read(factsRemoteYes) != before {
		t.Errorf("without a yes: %v\n%s", err, out)
	}
	out := w.excuse()
	if !strings.Contains(out, "10.0.0.9, before 10.0.0.5") || !strings.Contains(out, "set environment 41 up again") {
		t.Errorf("%s", out)
	}
	w.mustAllow(argsOf())
	lines(t, w.read(factsFile41), true, "\nIPAddressAllow=10.0.0.9\n")
}

// A yes of an older agent has no address.
func TestAYesWithoutAnAddressIsSaidAtTheSetup(t *testing.T) {
	addresses := []string{"10.0.0.5"}
	w := elsewhere(t, "db.example.com", &addresses)
	w.excuse()
	w.write(factsRemoteYes, strings.Replace(w.read(factsRemoteYes), `,"addresses":["10.0.0.5"]`, "", 1))
	w.refuses("no address", "sudo shiso-agent job allow databases --environment 41", argsOf())
}

func TestANameWithoutAnAddressIsNotAllowed(t *testing.T) {
	w := elsewhere(t, "db.example.com", &[]string{})
	if out, err := w.databases("yes", "allow", "--environment", "41", "--unit", odoo); err == nil || !strings.Contains(err.Error(), "address of the database server db.example.com cannot be found") || w.mode(factsRemoteYes) != 0 {
		t.Errorf("%v\n%s", err, out)
	}
}

// A PostgreSQL on TCP only has no socket folder: its unit must start all the same.
func TestTheFactsUnitStartsWithoutASocketFolder(t *testing.T) {
	w := readyWorld(t)
	w.mustAllow(argsOf())
	lines(t, w.read(factsFile41), true, "\nBindReadOnlyPaths=-/run/postgresql\n")
}

// Odoo's database is on this server now: there is no address to say yes to.
func TestADatabaseThatCameHomeAsksNothing(t *testing.T) {
	w := elsewhere(t, "db.example.com", &[]string{"10.0.0.5"})
	w.excuse()
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\n")
	if out := w.excuse(); !strings.Contains(out, "nothing changes") {
		t.Errorf("%s", out)
	}
}
