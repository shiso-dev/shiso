package client

import (
	"io"
	"net/http"
	"strings"
	"testing"
)

const secretsTask = "22222222-2222-4222-8222-222222222222"

func TestJobSecretsAreAskedForWithAnEmptySignedRequest(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.respond = func(_ int, _ rec, w http.ResponseWriter) {
		io.WriteString(w, `{"task_id":"`+secretsTask+`","values":{"password":"planted-7f3c0b1e-value"}}`)
	}
	values, err := h.client.JobSecrets(t.Context(), secretsTask)
	if err != nil || len(values) != 1 || values["password"] != "planted-7f3c0b1e-value" {
		t.Fatalf("%d values, %v", len(values), err)
	}
	r := h.recs[0]
	if r.method != "POST" || r.path != "/agent/v1/tasks/"+secretsTask+"/job-secrets" || len(r.body) != 0 || r.verdict != "" {
		t.Fatalf("%s %s, %d bytes, %q", r.method, r.path, len(r.body), r.verdict)
	}
	if strings.Contains(h.logs.String(), "planted") {
		t.Fatal("the value is in the log")
	}
}

func TestAnAnswerThatIsNotForThisTaskGivesNothingAndIsNotRepeated(t *testing.T) {
	for name, body := range map[string]string{
		"another task": `{"task_id":"33333333-3333-4333-8333-333333333333","values":{"password":"planted"}}`,
		"no values":    `{"task_id":"` + secretsTask + `","values":{}}`,
		"cut":          `{"task_id":"` + secretsTask + `","values":{"password":"planted`,
		"no text":      `{"task_id":"` + secretsTask + `","values":{"password":["planted"]}}`,
	} {
		h := newHarness(t, Range{1, 1})
		h.respond = func(_ int, _ rec, w http.ResponseWriter) { io.WriteString(w, body) }
		values, err := h.client.JobSecrets(t.Context(), secretsTask)
		if err == nil || values != nil {
			t.Errorf("%s: taken", name)
		} else if strings.Contains(err.Error(), "planted") {
			t.Errorf("%s: the error shows the value", name)
		}
	}
}

func TestARefusalOfTheSecretsIsAnError(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.respond = func(_ int, _ rec, w http.ResponseWriter) {
		w.WriteHeader(404)
		io.WriteString(w, `{"error":{"code":"task_not_found","message":"No secrets for this task."}}`)
	}
	if v, err := h.client.JobSecrets(t.Context(), secretsTask); err == nil || v != nil || len(h.recs) != 1 {
		t.Fatalf("%v after %d requests", err, len(h.recs))
	}
}
