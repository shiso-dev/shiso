package deploy

import (
	"strings"
	"testing"
)

// A record as the agent before wrote it: without, with and with both of the two fields that it has only now and then.
const (
	recordBefore = `{"version":1,"order":"` + recordHash + `","operation":"0a1b2c3d-0000-4000-8000-000000000001","phase":"done","accepted_at":"2027-01-15T08:00:00Z","closed_at":"","opened_at":"","outcome":"refused","reason":"not_built","was_running":false`
	recordHash   = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
)

// run.json is compared byte for byte, so every field has its place and its name for good.
func TestARunRecordHasOneFormWithEveryField(t *testing.T) {
	const later = `,"database":"prod","number":1800000000000`
	all := []string{`"step":"looking"`, `"failed_step":"updating"`, `"updating_at":"2027-01-15T08:01:00Z"`,
		`"ended_at":"2027-01-15T08:02:00Z"`, `"direction":"go_back"`, `"site":"answers"`}
	records := map[string]string{
		"as before":                     "",
		"with the database":             `,"database":"prod"`,
		"with the number":               `,"number":1800000000000`,
		"with every field":              later + "," + strings.Join(all, ","),
		"every new field, without them": "," + strings.Join(all, ","),
		"the site is silent":            `,"site":"silent"`,
	}
	for _, field := range all {
		records["only "+field] = "," + field
	}
	for name, more := range records {
		text := recordBefore + more + "}\n"
		r, err := ParseRun([]byte(text))
		if err != nil {
			t.Errorf("%s: %v", name, err)
			continue
		}
		if r.Text() != text {
			t.Errorf("%s: written again as %q", name, r.Text())
		}
	}
}

func TestARunRecordWithAnotherFieldOrOrderIsNotRead(t *testing.T) {
	for name, more := range map[string]string{
		"an unknown field":   `,"note":"x"`,
		"a new field, empty": `,"step":""`,
		"in another order":   `,"failed_step":"copying","step":"copying"`,
		"before the number":  `,"step":"copying","number":1`,
	} {
		if _, err := ParseRun([]byte(recordBefore + more + "}\n")); err == nil {
			t.Errorf("%s was read", name)
		}
	}
}
