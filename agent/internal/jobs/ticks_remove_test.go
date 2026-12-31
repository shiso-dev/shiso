package jobs

import "testing"

// Under `remove` of a part the two ticks are what the service has afterwards, each by itself: off takes the line away,
// on keeps it, or writes it where there was none.
func TestEachTickWhenABackupIsTakenAway(t *testing.T) {
	for name, c := range map[string]struct{ had, then [2]bool }{ // start and stop, logs
		"both stay":            {[2]bool{true, true}, [2]bool{true, true}},
		"start and stop stays": {[2]bool{true, true}, [2]bool{true, false}},
		"the logs stay":        {[2]bool{true, true}, [2]bool{false, true}},
		"both go":              {[2]bool{true, true}, [2]bool{false, false}},
		"logs come with it":    {[2]bool{true, false}, [2]bool{true, true}},
	} {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			o := backupOf("prod")
			o.Control, o.Logs = c.had[0], c.had[1]
			if r := w.setsUp(o); result(r) != "done" {
				t.Fatal(result(r))
			}
			w.nextNumber()
			away := noBackup()
			away.Control, away.Logs = c.then[0], c.then[1]
			if r := w.setsUp(away); result(r) != "done" {
				t.Fatal(result(r))
			}
			if control, logs := w.mayBe(odoo); control != c.then[0] || logs != c.then[1] {
				t.Errorf("control %v, logs %v", control, logs)
			}
		})
	}
}
