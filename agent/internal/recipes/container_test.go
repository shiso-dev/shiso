package recipes

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
)

const named = "acme-odoo-1"

// box is a Docker host with one container name; the container behind it can be replaced.
type box struct {
	svc
	id, status string
	replacedBy string // after the action the name belongs to this ID
}

func (b *box) ContainerAction(_ context.Context, verb, name string) (string, error) {
	b.calls = append(b.calls, verb+" "+name)
	b.status = map[string]string{"stop": "exited"}[verb]
	if b.status == "" {
		b.status, b.since = "running", b.since+1
	}
	acted := b.id
	if b.replacedBy != "" {
		b.id = b.replacedBy
	}
	return acted, nil
}

func (b *box) DockerGet(_ context.Context, path string) (int, []byte, error) {
	if path == "/containers/json?all=true" {
		body, _ := json.Marshal([]map[string]any{{"Id": b.id, "Names": []string{"/" + named}}})
		return 200, body, nil
	}
	if path != "/containers/"+b.id+"/json" {
		return 404, nil, nil
	}
	body, _ := json.Marshal(map[string]any{"State": map[string]any{"Status": b.status, "StartedAt": strings.Repeat("t", b.since)}})
	return 200, body, nil
}

func onBox(b *box, action string) (map[string]any, error) {
	return Service(context.Background(), b, action, map[string]any{"container": named}, 2e9, 1e6, nil)
}

// Rule 10: a paused container is neither running nor stopped, and SHISO did not pause it.
func TestAPausedContainerIsLeftAlone(t *testing.T) {
	for _, action := range []string{"start", "stop", "restart"} {
		b := &box{id: "aaaaaaaaaaaa", status: "paused"}
		out, err := onBox(b, action)
		if err == nil || !strings.Contains(err.Error(), "paused outside SHISO") || len(b.calls) != 0 || out["result"] != nil {
			t.Errorf("%s: %v %v %v", action, out, err, b.calls)
		}
	}
}

// The state that counts is that of the container the helper acted on, not of one that took its name.
func TestAContainerReplacedWhileWaitingIsNotASuccess(t *testing.T) {
	for _, action := range []string{"restart", "stop"} {
		b := &box{id: "aaaaaaaaaaaa", status: "running", replacedBy: "bbbbbbbbbbbb"}
		out, err := onBox(b, action)
		if err == nil || !strings.Contains(err.Error(), "the container was replaced; ask again") || out["result"] != nil {
			t.Errorf("%s: %v %v", action, out, err)
		}
	}
	b := &box{id: "aaaaaaaaaaaa", status: "running"}
	if out, err := onBox(b, "restart"); err != nil || out["result"] != "restarted" {
		t.Fatalf("%v %v", out, err)
	}
}
