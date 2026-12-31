package recipes

import (
	"bytes"
	"context"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
)

const placeUnit = "shiso-job-place-e7.service"

// said are the lines that the place job writes.
func said(result deploy.Result) []string {
	var out bytes.Buffer
	o := deploy.Output{W: &out}
	o.Start(runA)
	o.Done(result)
	return strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n")
}

func TestAPlaceStartsAndSaysHowItEnded(t *testing.T) {
	h := newUnit()
	folder := t.TempDir()
	r := place.Request{ID: runA, Environment: 7, Release: strings.Repeat("c", 40), Commit: strings.Repeat("c", 40), ContentNumber: strings.Repeat("a", 64), Keep: []string{}}
	h.onStart = func(*unitHost) {
		if text, err := os.ReadFile(folder + "/" + place.RequestFile); err != nil || string(text) != r.Text() {
			t.Errorf("the request is %q, %v", text, err)
		}
		h.state = "active"
		h.say(placeUnit, runA, said(nil)[0])
	}
	out, err := StartPlace(context.Background(), h, placeUnit, folder, r, 300*time.Millisecond, time.Millisecond)
	// The journal had nothing of the unit before: the cursor still has to be one that the status task takes.
	if err != nil || out["result"] != "started" || out["invocation_id"] != runA || out["cursor"] == "" {
		t.Fatalf("got %v, %v", out, err)
	}
	status := func() map[string]any {
		got, err := PlaceStatus(context.Background(), h, placeUnit, runA, out["cursor"].(string), time.Millisecond)
		if err != nil {
			t.Fatal(err)
		}
		delete(got, "cursor")
		delete(got, "invocation_id")
		return got
	}
	if got := status(); !reflect.DeepEqual(got, map[string]any{"state": "running"}) {
		t.Fatal(got)
	}
	h.state = "inactive"
	h.say(placeUnit, runA, said(deploy.Result{"result": {"refused"}, "release": {"x"}, "reason": {"module_too_deep"}, "folder": {"a/b/c/d"}, "releases": {"one", "two"}})[1:]...)
	want := map[string]any{"state": "failed", "error": "module_too_deep", "folder": "a/b/c/d", "releases": []any{"one", "two"}}
	if got := status(); !reflect.DeepEqual(got, want) {
		t.Fatal(got)
	}
}

func TestAPlaceThatMayNotStart(t *testing.T) {
	h := newUnit()
	h.state = "active"
	out, err := StartPlace(context.Background(), h, placeUnit, t.TempDir(), place.Request{}, time.Millisecond, time.Millisecond)
	if err == nil || out["error"] != "busy" || len(h.verbs) > 0 {
		t.Fatal(out, err)
	}
}

func TestNoRecipeStartsAPlace(t *testing.T) {
	for _, name := range []string{"core.place.start", "core.place.status"} {
		if _, there := blocks.Lookup(name); there {
			t.Errorf("%s is a block that a recipe can use", name)
		}
	}
}
