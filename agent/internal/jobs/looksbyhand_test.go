package jobs

import (
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// A backup job that was named by hand carries no environment: its backups never count for an order, and while it runs
// against this Odoo it refuses the run like any other.
func TestABackupJobNamedByHand(t *testing.T) {
	const id = "20270115T000000Z-abcdefgh"
	t.Run("its backup does not count", func(t *testing.T) {
		d := deployable(t)
		b := d.holds(d.backupsOf("nightly", "prod"), id, "prod", manifestOf("prod", true))
		d.ends("backup_missing", ofDeploy("backups", []any{b}))
	})
	for name, c := range map[string]struct {
		change func(*backupUnit)
		want   string
	}{
		"of this Odoo": {func(*backupUnit) {}, "job_running"},
		"of another Odoo": {func(u *backupUnit) {
			u.Service, u.User, u.Role, u.Conf = "odoo-18.service", "other", "other", "/etc/odoo/dev.conf"
		}, notBuilt},
	} {
		t.Run("running, "+name, func(t *testing.T) {
			d := deployable(t)
			d.backupsOf("nightly", "prod", c.change)
			d.isIn("shiso-job-backup-nightly.service", "active")
			d.ends(c.want)
		})
	}
	t.Run("running, and nobody can say whose it is", func(t *testing.T) {
		d := deployable(t)
		d.unitRuns("shiso-job-backup-old.service", "odoo", "[Service]\nUser=odoo\n", "active")
		d.ends("job_running")
	})
}

// A restore test under a free name, of another environment number, refuses the run while it uses this Odoo.
func TestARestoreTestNamedByHand(t *testing.T) {
	d := deployable(t)
	u := restoreUnit{Name: "weekly", Environment: "40", Service: odoo, Port: 5432}
	d.unitRuns(u.unit()+".service", "root", u.render(), "active")
	d.ends("job_running")
}

// A number that only the record of the last run holds is kept before that record is replaced.
func TestANumberOfTheLastRecordOnlyIsKept(t *testing.T) {
	d := deployable(t)
	far := d.number() + 10*60*60*1000
	d.write(run41, deploy.Run{Version: 1, Order: strings.Repeat("a", 64), Operation: agentID, Phase: deploy.RunDone,
		AcceptedAt: "2027-01-15T08:00:00Z", Outcome: "refused", Reason: wordNotBuilt, Number: far}.Text())
	if err := os.Chmod(d.s.at(run41), 0o600); err != nil {
		t.Fatal(err)
	}
	d.ends(wordNotBuilt)
	state, err := deploy.ParseState([]byte(d.read(state41)))
	if err != nil || !state.Spent(far) || state.LastNumber != d.number() {
		t.Errorf("%+v %v", state, err)
	}
}
