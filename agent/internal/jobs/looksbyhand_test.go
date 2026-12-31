package jobs

import "testing"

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
