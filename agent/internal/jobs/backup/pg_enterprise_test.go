//go:build realpg

package backup

import (
	"encoding/json"
	"maps"
	"strings"
	"testing"
)

// Whatever stands in the client's database, the backup is made; what has not the form of Odoo's own
// words is left out.
func TestPGWhatOdooWroteAboutItsSubscription(t *testing.T) {
	const (
		checked = `ALTER TABLE ir_cron ADD lastcall timestamp; INSERT INTO ir_cron (id, name, lastcall) VALUES (7, 'publisher', '2026-12-20 02:10:03.456');
INSERT INTO ir_model_data VALUES ('mail', 'ir_cron_module_update_notification', 'ir.cron', 7);`
		installed = `INSERT INTO ir_module_module VALUES ('web_enterprise', '17.0.1.0', 'installed');`
		id        = "1b95bc50c157d62c759f67e139e85c4484fd00ea9e4df270a3e89413532c1fa4" // of uuid-1
	)
	param := func(key, value string) string {
		return "INSERT INTO ir_config_parameter VALUES ('database." + key + "', " + value + ");"
	}
	for name, c := range map[string]struct {
		sql  string
		want map[string]any
	}{
		"Community": {"", map[string]any{"enterprise": false}},
		"Enterprise": {installed + checked + param("expiration_date", "'2027-03-12 00:00:00'") + param("expiration_reason", "'renewal'") + param("enterprise_code", "'M12345678'"),
			map[string]any{"enterprise": true, "enterprise_until": "2027-03-12", "enterprise_reason": "renewal", "odoo_checked_at": "2026-12-20T02:10:03Z"}},
		"a date alone":     {installed + param("expiration_date", "'2027-03-12'"), map[string]any{"enterprise": true, "enterprise_until": "2027-03-12"}},
		"nothing written":  {installed, map[string]any{"enterprise": true}},
		"empty":            {installed + param("expiration_date", "NULL") + param("expiration_reason", "''"), map[string]any{"enterprise": true}},
		"not of Odoo":      {installed + param("expiration_date", `E'soon\n\tor later'`) + param("expiration_reason", `'<b>pay "me"</b>'`), map[string]any{"enterprise": true, "enterprise_reason": "unknown"}},
		"a huge value":     {installed + param("expiration_reason", "repeat('x', 50000000)"), map[string]any{"enterprise": true, "enterprise_reason": "unknown"}},
		"twice":            {installed + param("expiration_date", "'2027-03-12'") + param("expiration_date", "'2027-03-12'"), map[string]any{"enterprise": true, "enterprise_until": "2027-03-12"}},
		"a cron never run": {installed + strings.Replace(checked, "'2026-12-20 02:10:03.456'", "NULL", 1), map[string]any{"enterprise": true}},
		"a cron of never":  {installed + strings.Replace(checked, "'2026-12-20 02:10:03.456'", "'infinity'", 1), map[string]any{"enterprise": true}},
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t, 1)
			sql(t, w.db, c.sql+"SELECT 1")
			if err := w.run(); err != nil {
				t.Fatalf("%v %s", err, w.failure())
			}
			lines := strings.Split(strings.TrimSpace(w.out.String()), "\n")
			last := lines[len(lines)-1]
			var said map[string]any
			if err := json.Unmarshal([]byte(last), &said); err != nil {
				t.Fatal(err)
			}
			maps.DeleteFunc(said, func(k string, _ any) bool {
				return !strings.HasPrefix(k, "enterprise") && !strings.HasPrefix(k, "odoo_")
			})
			want := maps.Clone(c.want)
			want["odoo_id_sha256"] = id
			if !maps.Equal(said, want) {
				t.Errorf("%v, want %v", said, want)
			}
			if strings.Contains(w.out.String(), "M12345678") || strings.Contains(w.out.String(), "uuid-1") {
				t.Errorf("the code and the ID stay on the server: %s", w.out.String())
			}
			if _, ok := ParseLine(last); !ok {
				t.Errorf("the agent does not read %s", last)
			}
		})
	}
}

// Without an ID nothing is said: two databases without one are not the same.
func TestPGNoOdooID(t *testing.T) {
	for _, change := range []string{"DELETE FROM ir_config_parameter", "UPDATE ir_config_parameter SET value = ''", "UPDATE ir_config_parameter SET value = NULL"} {
		w := newWorld(t, 1)
		sql(t, w.db, change)
		if err := w.run(); err != nil {
			t.Fatalf("%v %s", err, w.failure())
		}
		if out := w.out.String(); strings.Contains(out, "odoo_id") || !strings.Contains(out, `"enterprise":false`) {
			t.Errorf("%s: %s", change, out)
		}
	}
}
