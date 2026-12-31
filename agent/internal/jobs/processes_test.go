package jobs

// A process whose command line is not read still counts with its user and groups.

import (
	"os"
	"slices"
	"strconv"
	"strings"
	"testing"
)

func TestTheGroupsOfAProcessWithALongCommandLine(t *testing.T) {
	w := newWorld(t)
	pid := w.units[odoo]["MainPID"]
	w.hasGroups(pid, "4041", "4041", strconv.Itoa(os.Getgid()))
	w.write("/proc/"+pid+"/cmdline", strings.Repeat("a", maxSmall+1))
	w.unitOfAGroup()
	w.refuses("a long command line", "other.service", argsOf())
}

func TestCommandLinesThatAreTooMuchTogether(t *testing.T) {
	w := newWorld(t)
	var pids []string
	for i := range keptMax/maxSmall + 3 {
		pid := strconv.Itoa(700 + i)
		pids = append(pids, pid)
		w.write("/proc/"+pid+"/cmdline", strings.Repeat("a", maxSmall))
		w.hasGroups(pid, "4041", "4041", "44")
	}
	w.write("/sys/fs/cgroup/system.slice/"+odoo+"/cgroup.procs", strings.Join(append(pids, w.units[odoo]["MainPID"]), "\n"))
	units, err := w.s.units(t.Context(), odoo)
	if err != nil {
		t.Fatal(err)
	}
	all, err := w.s.running(units[0])
	if err == nil || strings.Count(err.Error(), "together") != 1 {
		t.Error("said:", err)
	}
	if len(all) != len(pids)+1 {
		t.Fatal("processes:", len(all))
	}
	for _, r := range all {
		if len(r.argv) == 0 || !slices.Equal(r.uids[:1], []string{"4041"}) || len(r.gids) == 0 {
			t.Errorf("%s: %d words, %v %v", r.pid, len(r.argv), r.uids, r.gids)
		}
	}
}
