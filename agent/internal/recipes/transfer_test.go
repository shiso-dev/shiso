package recipes

import (
	"context"
	"encoding/json"
	"os"
	"os/user"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
)

const transferUnit = "shiso-job-transfer-e7.service"

// transferHost is a unitHost whose unit also has a user.
type transferHost struct {
	*unitHost
	user string
}

func (h transferHost) SystemdShow(ctx context.Context, unit string, properties ...string) (string, error) {
	text, err := h.unitHost.SystemdShow(ctx, unit, properties...)
	if len(properties) == 1 && properties[0] == "User" {
		return "User=" + h.user + "\n", nil
	}
	return text, err
}

func transferRig(t *testing.T, account string) (transferHost, string, transfer.Request) {
	old := transferUser
	me, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	transferUser = func(int64) string { return me.Username } // the job of the tests is this process
	t.Cleanup(func() { transferUser = old })
	if account == "" {
		account = me.Username
	}
	h := transferHost{&unitHost{state: "inactive"}, account}
	return h, t.TempDir(), transfer.Request{ID: strings.Repeat("c", 32), Environment: 7, Kind: "local", Folder: "/srv/backups"}
}

func startTransfer(h transferHost, folder string, r transfer.Request) (map[string]any, error) {
	return StartTransfer(context.Background(), h, transferUnit, folder, r, func(context.Context) (map[string]string, error) {
		return nil, context.Canceled
	}, time.Second, time.Millisecond)
}

func TestOnlyTheTransferJobOfTheEnvironmentIsStarted(t *testing.T) {
	for _, user := range []string{"odoo", "shiso-transfer-8"} {
		h, folder, r := transferRig(t, user)
		out, err := startTransfer(h, folder, r)
		if err == nil || out["error"] != "job_not_allowed" || len(h.verbs) != 0 {
			t.Fatal(user, out, err, h.verbs)
		}
		if _, err := os.Stat(filepath.Join(folder, transfer.RequestFile)); err == nil {
			t.Fatal("a request was left")
		}
	}
}

func TestATransferThatDoesSomethingIsNotStartedAgain(t *testing.T) {
	h, folder, r := transferRig(t, "")
	h.state = "activating"
	if out, err := startTransfer(h, folder, r); err == nil || out["error"] != "busy" || len(h.verbs) != 0 {
		t.Fatal(out, err)
	}
}

func TestATransferStartsAndSaysWhichRun(t *testing.T) {
	h, folder, r := transferRig(t, "")
	h.onStart = func(u *unitHost) {
		u.say(transferUnit, runA, `{"v":1,"event":"started","id":"`+r.ID+`"}`, `{"v":1,"event":"tested"}`)
	}
	out, err := startTransfer(h, folder, r)
	if err != nil || out["result"] != "started" || out["invocation_id"] != runA || out["cursor"] != "1" {
		t.Fatal(out, err)
	}
	if text, _ := os.ReadFile(filepath.Join(folder, transfer.RequestFile)); string(text) != r.Text() {
		t.Fatalf("%s", text)
	}
	status, err := TransferStatus(context.Background(), h, transferUnit, runA, "1", time.Millisecond)
	if err != nil || status["state"] != "done" {
		t.Fatal(status, err)
	}
}

func TestWhatATransferEndedWith(t *testing.T) {
	for line, want := range map[string]map[string]any{
		`{"v":1,"event":"tested","until":"2027-05-04"}`:            {"state": "done", "until": "2027-05-04"},
		`{"v":1,"event":"failed","error":"storage","code":"full"}`: {"state": "failed", "error": "storage", "code": "full"},
		`the login is AKIA`: {"state": "failed", "error": "ended_without_result"},
	} {
		h, _, _ := transferRig(t, "")
		h.say(transferUnit, runA, line)
		out, err := TransferStatus(context.Background(), h, transferUnit, runA, "", time.Millisecond)
		if err != nil {
			t.Fatal(err)
		}
		delete(out, "invocation_id")
		delete(out, "cursor")
		got, _ := json.Marshal(out)
		wanted, _ := json.Marshal(want)
		if string(got) != string(wanted) {
			t.Fatalf("%s: %s", line, got)
		}
	}
}

// S3: the job asks for its secrets, so a start without them is none.
func TestAnS3TransferWithoutItsSecretsIsNotStarted(t *testing.T) {
	h, folder, r := transferRig(t, "")
	r.Kind, r.Folder = "s3", ""
	for _, values := range []map[string]string{nil, {"STORAGE_KEY_ID": "a"}, {"STORAGE_KEY_ID": "a", "STORAGE_SECRET": "b", "STORAGE_PLACE": "{}", "RESTIC_PASSWORD_COMMAND": "x"}} {
		_, err := StartTransfer(context.Background(), h, transferUnit, folder, r,
			func(context.Context) (map[string]string, error) { return values, nil }, time.Second, time.Millisecond)
		if err == nil || len(h.verbs) != 0 {
			t.Fatal(values, err, h.verbs)
		}
	}
}

// The job asks for its login while it starts, over the socket in the request folder; nothing of it is in a file or in
// what the start answers.
func TestAnS3TransferGetsItsLoginFromTheAgent(t *testing.T) {
	h, folder, r := transferRig(t, "")
	r.Kind, r.Folder = "s3", ""
	login := map[string]string{"STORAGE_KEY_ID": "PLANTEDID", "STORAGE_SECRET": "planted-secret", "STORAGE_PLACE": "{}"}
	taken := make(chan error, 1)
	h.onStart = func(u *unitHost) {
		u.state = "active"
		u.say(transferUnit, runA, `{"v":1,"event":"started","id":"`+r.ID+`"}`)
		go func() {
			_, err := secrets.Take(folder, transferUser(7), "STORAGE_KEY_ID", "STORAGE_SECRET", "STORAGE_PLACE")
			taken <- err
		}()
	}
	out, err := StartTransfer(context.Background(), h, transferUnit, folder, r,
		func(context.Context) (map[string]string, error) { return login, nil }, 5*time.Second, time.Millisecond)
	if err != nil || out["result"] != "started" {
		t.Fatal(out, err)
	}
	if err := <-taken; err != nil {
		t.Fatal(err)
	}
	answer, _ := json.Marshal(out)
	files, _ := filepath.Glob(filepath.Join(folder, "*"))
	for _, f := range files {
		text, _ := os.ReadFile(f)
		answer = append(answer, text...)
	}
	for _, planted := range []string{"PLANTEDID", "planted-secret"} {
		if strings.Contains(string(answer), planted) {
			t.Fatalf("%s", answer)
		}
	}
	if transfer.User(7) != "shiso-transfer-7" {
		t.Fatal(transfer.User(7))
	}
}
