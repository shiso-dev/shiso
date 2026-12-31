package statement

// update_minutes: how long one database may take to be copied and updated. 0 without modules, else 1 to 1440.

import (
	"encoding/json"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
)

func TestAnOrderSaysHowLongAnUpdateMayTake(t *testing.T) {
	f := vectors(t)
	base := f.find(t, "production-with-code")
	const absent = "absent"
	with := []any{"sale_acme", "stock_acme"}
	for name, c := range map[string]struct {
		modules []any
		minutes any
		ok      bool
	}{
		"one minute":              {with, 1, true},
		"two hours":               {with, 120, true},
		"a day":                   {with, 1440, true},
		"no modules, no minutes":  {[]any{}, 0, true},
		"modules without minutes": {with, 0, false},
		"minutes without modules": {[]any{}, 1, false},
		"over a day":              {with, 1441, false},
		"negative":                {with, -1, false},
		"as text":                 {with, "120", false},
		"null":                    {[]any{}, nil, false},
		"a fraction":              {with, 1.5, false},
		"missing with modules":    {with, absent, false},
		"missing without modules": {[]any{}, absent, false},
	} {
		t.Run(name, func(t *testing.T) {
			var order map[string]any
			if err := json.Unmarshal([]byte(base.Text), &order); err != nil {
				t.Fatal(err)
			}
			dep := order["deploy"].(map[string]any)
			dep["modules"], dep["update_minutes"] = c.modules, c.minutes
			if c.minutes == absent {
				delete(dep, "update_minutes")
			}
			raw, err := json.Marshal(order)
			if err != nil {
				t.Fatal(err)
			}
			text, err := canonicaljson.Canonicalize(raw)
			if err != nil {
				if c.ok {
					t.Fatal(err)
				}
				return // no canonical text of it can be signed
			}
			got, err := Verify(text, f.sign(t, string(text)), f.server(t, base.Server), base.Now)
			if !c.ok {
				expect(t, err, ErrBadStatement.Code)
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			// What was signed is what the job gets.
			read, err := json.Marshal(got.Deploy)
			if err != nil {
				t.Fatal(err)
			}
			var back map[string]any
			if err := json.Unmarshal(read, &back); err != nil || back["update_minutes"] != float64(c.minutes.(int)) {
				t.Errorf("the job gets update_minutes %v, %v", back["update_minutes"], err)
			}
		})
	}
}

// The server and SHISO are held together by the shared vectors (scripts/protocol_vectors.py).
func TestTheSharedVectorsHoldTheLimitsOfTheUpdateMinutes(t *testing.T) {
	cases := map[string]vectorCase{}
	for _, c := range vectors(t).Cases {
		cases[c.ID] = c
	}
	for id, want := range map[string]struct {
		error   string // "": accepted
		minutes any
	}{
		"production-with-code":           {"", float64(120)},
		"update-minutes-one":             {"", float64(1)},
		"update-minutes-a-day":           {"", float64(1440)},
		"no-backup-no-modules":           {"", float64(0)},
		"modules-without-update-minutes": {ErrBadStatement.Code, float64(0)},
		"update-minutes-without-modules": {ErrBadStatement.Code, float64(1)},
		"update-minutes-over-a-day":      {ErrBadStatement.Code, float64(1441)},
		"update-minutes-negative":        {ErrBadStatement.Code, float64(-1)},
		"update-minutes-as-text":         {ErrBadStatement.Code, "120"},
		"without-deploy.update_minutes":  {ErrBadStatement.Code, nil},
	} {
		c, ok := cases[id]
		if !ok {
			t.Errorf("no vector %q", id)
			continue
		}
		got := ""
		if c.Error != nil {
			got = *c.Error
		}
		var order struct {
			Deploy map[string]any `json:"deploy"`
		}
		if err := json.Unmarshal([]byte(c.Text), &order); err != nil {
			t.Fatal(err)
		}
		if got != want.error || order.Deploy["update_minutes"] != want.minutes {
			t.Errorf("%s: error %q, update_minutes %v; want %q, %v", id, got, order.Deploy["update_minutes"], want.error, want.minutes)
		}
	}
}
