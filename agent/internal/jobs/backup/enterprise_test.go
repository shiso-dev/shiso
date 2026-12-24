package backup

import (
	"strings"
	"testing"
)

// The last line says what Odoo wrote down about its subscription. The job runs as the client's own
// user, so each of these texts has one form, and nothing else passes.
func TestWhatALineSaysAboutTheSubscription(t *testing.T) {
	const end = `{"v":1,"event":"done","attempt":1,"files":3,"bytes":36,"complete":true,"backup":"20261223T101634Z-cgkwdxpx","manifest_sha256":"08258c65f7e6c0605849022375352655db9ed310f354be0966fae572e0e30e7a"`
	sum := strings.Repeat("0", 64)
	for more, ok := range map[string]bool{
		``:                    true, // of a job from before
		`,"enterprise":false`: true,
		`,"enterprise":true,"enterprise_until":"2027-03-12","enterprise_reason":"renewal","odoo_checked_at":"2026-12-20T02:10:00Z","odoo_id_sha256":"` + sum + `"`: true,
		`,"enterprise":"yes"`:                                          false,
		`,"enterprise_until":"2027-03-12"`:                             false, // without the word that there is one
		`,"enterprise":true,"enterprise_until":"12 March"`:             false,
		`,"enterprise":true,"enterprise_until":"2027-02-30"`:           false,
		`,"enterprise":true,"enterprise_reason":"free text"`:           false,
		`,"enterprise":true,"odoo_checked_at":"2026-12-20 02:10"`:      false,
		`,"enterprise":true,"odoo_id_sha256":"1f0c-the-id-itself"`:     false,
		`,"enterprise":true,"enterprise_code":"M12345678"`:             false, // never leaves the server
		`,"enterprise":true,"enterprise_reason":"renewal\nX","x":true`: false,
	} {
		if _, got := ParseLine(end + more + "}"); got != ok {
			t.Errorf("%s: %v", more, got)
		}
	}
	for _, line := range []string{`{"v":1,"event":"progress","enterprise":true}`, `{"v":1,"event":"failed","error":"storage_full","enterprise":false}`} {
		if _, got := ParseLine(line); got {
			t.Errorf("only a finished backup says it: %s", line)
		}
	}
}
