package jobs

import "testing"

func TestTheLevelOfTheLoggerThatTellsOfALoadedRegistryCounts(t *testing.T) {
	for value, fine := range map[string]bool{
		"odoo.modules:INFO": true, "odoo.modules:DEBUG": true, "odoo.modules:NOTSET": true, ":ERROR": true,
		"odoo.modules.loading:DEBUG,odoo:ERROR": true, "odoo:ERROR": false,
		"odoo.modules:RUNBOT": false, "odoo.modules.loading:NOTSET,odoo:ERROR": false, "odoo.modules:ERROR,odoo.modules:NOTSET": true,
	} {
		if err := hidesLog(List{}, map[string]string{"log_handler": value}); (err == nil) != fine {
			t.Errorf("%q: %v", value, err)
		}
	}
}
