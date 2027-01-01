//go:build realhost

package jobs

import (
	"os"
	"os/exec"
	"regexp"
	"strings"
	"testing"
	"time"
)

// restarts are the lines of the deploy unit that say when it is started again, with a shorter wait.
func restarts(t *testing.T) (unit, service string) {
	t.Helper()
	text := List{Name: "probe", Environment: 4199, Service: "systemd:odoo.service"}.render("")
	lines := func(key string) string {
		found := regexp.MustCompile(`(?m)^(?:`+key+`)=.*$`).FindAllString(text, -1)
		if len(found) == 0 {
			t.Fatalf("the deploy unit has no %s", key)
		}
		return strings.Join(found, "\n") + "\n"
	}
	return "[Unit]\n" + lines("StartLimitIntervalSec"), "[Service]\n" + lines("Type|Restart|RestartForceExitStatus") + "RestartSec=1s\n"
}

func comes(t *testing.T, path, what string) {
	t.Helper()
	for range 100 {
		if _, err := os.Stat(path); err == nil {
			return
		}
		time.Sleep(200 * time.Millisecond)
	}
	t.Fatal(what)
}

func TestRealSystemdStartsAJobAgainAfter2(t *testing.T) {
	const name, flag = "shiso-probe-crash.service", "/run/shiso-probe-crash"
	remove := func() { os.Remove(flag); os.Remove(flag + ".2") }
	remove()
	t.Cleanup(remove)
	unit, service := restarts(t)
	probeUnit(t, name, unit+service+"ExecStart=/bin/sh -c '[ -e "+flag+" ] && { touch "+flag+".2; exec sleep 60; }; touch "+flag+"; exit 2'\n")
	systemd(t, "daemon-reload")
	exec.Command("systemctl", "start", "--no-block", name).Run()
	comes(t, flag+".2", "the job was not started again after it ended with 2")
}

func TestRealSystemdStartsAJobAgainWhenItsFolderAppears(t *testing.T) {
	const name, folder = "shiso-probe-folder.service", "/var/lib/shiso-probe-folder"
	os.RemoveAll(folder)
	t.Cleanup(func() { os.RemoveAll(folder) })
	unit, service := restarts(t)
	probeUnit(t, name, unit+service+"ProtectSystem=strict\nReadWritePaths="+folder+"\nExecStart=/bin/sh -c 'touch "+folder+"/ran; exec sleep 60'\n")
	systemd(t, "daemon-reload")
	exec.Command("systemctl", "start", "--no-block", name).Run()
	status := ""
	for range 100 {
		if status = systemd(t, "show", "--property=ExecMainStatus", "--value", name); status == "226" {
			break
		}
		time.Sleep(200 * time.Millisecond)
	}
	if status != "226" {
		t.Fatalf("without its folder the job ends with %s, want 226", status)
	}
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	comes(t, folder+"/ran", "the job was not started again when its folder was there")
}
