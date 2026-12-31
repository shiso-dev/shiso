package jobs

import (
	"crypto/ed25519"
	"encoding/base64"
	"os"
	"reflect"
	"testing"
)

func TestWhatTheAgentSaysAboutTheYes(t *testing.T) {
	public, _, _ := ed25519.GenerateKey(nil)
	key := base64.StdEncoding.EncodeToString(public)
	stands := yes{Version: 1, Keys: []string{key}, Since: "2026-12-30T10:00:00Z", Backups: backupsDefault, Postgres: postgresDefault, LowestNumber: 1}
	w := newWorld(t)
	says := func(name string, want []string) {
		t.Helper()
		got, since := w.s.approvalKeys()
		if !reflect.DeepEqual(got, want) {
			t.Errorf("%s: %#v, want %#v", name, got, want)
		}
		if (len(got) > 0) != (since == stands.Since) {
			t.Errorf("%s: since %q", name, since)
		}
	}
	if err := os.Remove(w.s.at(yesPath)); err != nil {
		t.Fatal(err)
	}
	says("no yes", []string{})
	w.write(yesPath, stands.text())
	says("a yes", []string{key})
	w.write(yesPath, stands.text()+" ")
	says("no order would count", []string{})
}
