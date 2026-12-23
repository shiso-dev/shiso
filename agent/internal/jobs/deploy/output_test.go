package deploy

import (
	"bytes"
	"fmt"
	"slices"
	"strings"
	"testing"
)

const id = "0123456789abcdef0123456789abcdef"

func lines(t *testing.T, r Result) []string {
	t.Helper()
	var out bytes.Buffer
	o := Output{W: &out}
	o.Start(id)
	o.Done(r)
	all := strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n")
	for _, l := range all {
		if len(l) > MaxLine {
			t.Errorf("a line of %d bytes", len(l))
		}
	}
	return all
}

// gather reads as the agent does. ended is false while the run may still say more.
func gather(text []string) (r Result, ended bool, err error) {
	g := Gather{ID: id}
	for _, l := range text {
		if ended, err = g.Add(l); err != nil || ended {
			return g.Result, ended, err
		}
	}
	return g.Result, false, nil
}

func TestAResultOfManyLines(t *testing.T) {
	want := Result{"result": {"checked"}, "service": {"systemd:odoo-17.service"}, "release": {""},
		"reason": {strings.Repeat("a long path, with \"quotes\", <tags> and é ", 150)}}
	for i := range 40 {
		want["shared"] = append(want["shared"], fmt.Sprintf("service:odoo-%d-%s.service", i, strings.Repeat("x", 180)))
	}
	text := lines(t, want)
	if len(text) < 50 {
		t.Fatalf("%d lines", len(text))
	}
	got, ended, err := gather(text)
	if err != nil || !ended || len(got) != len(want) {
		t.Fatalf("%v %v %v", ended, err, got)
	}
	for k := range want {
		if !slices.Equal(got[k], want[k]) {
			t.Errorf("%s: %q, want %q", k, got[k], want[k])
		}
	}
}

// Less than everything is never a shorter list: it is no result.
func TestAResultWithAGapIsNoResult(t *testing.T) {
	r := Result{"result": {"checked"}, "shared": {"service:a.service", "service:b.service", "service:c.service"}, "reason": {strings.Repeat("x", 900)}}
	good := lines(t, r)
	end := len(good) - 1
	for i := 1; i < end; i++ {
		missing := slices.Delete(slices.Clone(good), i, i+1)
		twice := slices.Insert(slices.Clone(good), i, good[i])
		swapped := slices.Clone(good)
		swapped[i], swapped[i+1] = swapped[i+1], swapped[i]
		for what, text := range map[string][]string{"missing": missing, "twice": twice, "swapped": swapped} {
			if _, _, err := gather(text); err == nil {
				t.Errorf("part %d %s: accepted", i, what)
			}
		}
	}
	if _, ended, err := gather(good[:end]); ended || err != nil {
		t.Errorf("not at its end yet: %v %v", ended, err)
	}
	for what, change := range map[string]func([]string) []string{
		"another request":   func(l []string) []string { l[0] = strings.Replace(l[0], "0123", "9999", 1); return l },
		"no start":          func(l []string) []string { return l[1:] },
		"two starts":        func(l []string) []string { return slices.Insert(l, 1, l[0]) },
		"a line of another": func(l []string) []string { return slices.Insert(l, 1, "panic: x") },
		"an unknown key":    func(l []string) []string { l[1] = strings.Replace(l[1], `"key":"`, `"key":"x`, 1); return l },
		"an unknown field":  func(l []string) []string { l[1] = strings.Replace(l[1], `{"v":1`, `{"v":1,"x":1`, 1); return l },
		"another version":   func(l []string) []string { l[1] = strings.Replace(l[1], `{"v":1`, `{"v":2`, 1); return l },
		"a wrong count":     func(l []string) []string { l[end] = strings.Replace(l[end], `"parts":`, `"parts":1`, 1); return l },
		"an unfinished value": func(l []string) []string {
			l[end-1] = strings.Replace(l[end-1], `"value":`, `"more":true,"value":`, 1)
			return l
		},
		"failed": func(l []string) []string { return []string{l[0], `{"v":1,"event":"failed","error":"bad_list"}`} },
	} {
		if _, _, err := gather(change(slices.Clone(good))); err == nil {
			t.Errorf("%s: accepted", what)
		}
	}
	// A start without a request ends well and says nothing: that is no answer to one.
	if _, ended, err := gather([]string{`{"v":1,"event":"done"}`}); err == nil {
		t.Errorf("a run without a request: %v", ended)
	}
}

func TestAResultThatIsTooLargeSaysSo(t *testing.T) {
	r := Result{"result": {"checked"}}
	for range 400 {
		r["shared"] = append(r["shared"], strings.Repeat("x", 200))
	}
	text := lines(t, r)
	if len(text) != 2 || !strings.Contains(text[1], `"error":"too_large"`) {
		t.Errorf("%d lines, the last: %s", len(text), text[len(text)-1])
	}
}
