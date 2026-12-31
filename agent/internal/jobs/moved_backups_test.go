package jobs

import "testing"

// SHISO numbers its environments itself, so after a server moved, the new one finds /var/backups/shiso/e41-d7 of the
// old one: the same folder, database and user of Odoo. The installer renamed the group there, which keeps its number.
func TestNoBackupIntoTheFolderThatAMoveLeft(t *testing.T) {
	for name, newGroup := range map[string]bool{"first setup": false, "a setup that was cut off after its group": true} {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			w.write(finishedOne, "{}")
			w.write(backupInto+"/database", "prod\n")
			w.owned[backupInto] = [2]string{"4041", "980"}
			w.users["shiso-old-980"], w.groups["shiso-old-980"] = "980 shiso-old-980", "980"
			w.comments["shiso-old-980"] = transferComment
			if newGroup {
				w.users["shiso-transfer-41"], w.groups["shiso-transfer-41"] = "990 shiso-transfer-41", "990"
				w.comments["shiso-transfer-41"] = transferComment
			}
			w.refusesBackup("An earlier SHISO may have left it", backupOf("prod"))
			if w.read(finishedOne) != "{}" {
				t.Error("a backup is gone")
			}
		})
	}
}
