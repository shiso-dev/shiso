//go:build realhost

package jobs

// What only a real systemd can say: a job that ends with 75 is started again, and a mark keeps an enabled service
// from starting. Run as root, as the other tests of this tag.

import (
	"os"
	"os/exec"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

func systemd(t *testing.T, args ...string) string {
	t.Helper()
	out, err := exec.Command("systemctl", args...).CombinedOutput()
	if err != nil {
		t.Fatalf("systemctl %v: %v: %s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func probeUnit(t *testing.T, name, text string) {
	t.Helper()
	path := unitDir + "/" + name
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		exec.Command("systemctl", "disable", "--now", name).Run()
		os.Remove(path)
		os.RemoveAll(path + ".d")
		exec.Command("systemctl", "daemon-reload").Run()
	})
}

// The restart lines are those of the deploy unit, with a shorter wait.
func TestRealSystemdStartsAJobAgainAfter75(t *testing.T) {
	const name, flag = "shiso-probe-again.service", "/run/shiso-probe-again"
	unit := List{Name: "probe", Environment: 4199, Service: "systemd:odoo.service"}.render("")
	lines := func(key string) string {
		found := regexp.MustCompile(`(?m)^(?:`+key+`)=.*$`).FindAllString(unit, -1)
		if len(found) == 0 {
			t.Fatalf("the deploy unit has no %s", key)
		}
		return strings.Join(found, "\n") + "\n"
	}
	os.Remove(flag)
	t.Cleanup(func() { os.Remove(flag) })
	probeUnit(t, name, "[Unit]\n"+lines("StartLimitIntervalSec")+"[Service]\nType=oneshot\n"+
		"ExecStart=/bin/sh -c '[ -e "+flag+".2 ] && exit 0; [ -e "+flag+" ] && touch "+flag+".2; touch "+flag+"; exit 75'\n"+
		lines("Restart|RestartForceExitStatus")+"RestartSec=1s\n")
	t.Cleanup(func() { os.Remove(flag + ".2") })
	systemd(t, "daemon-reload")
	exec.Command("systemctl", "start", "--no-block", name).Run()
	for range 100 {
		if _, err := os.Stat(flag + ".2"); err == nil {
			return
		}
		time.Sleep(200 * time.Millisecond)
	}
	t.Error("the job was not started again until it ended well")
}

func TestRealSystemdDoesNotStartAClosedServiceThatIsEnabled(t *testing.T) {
	const name = "shiso-probe-closed.service"
	mark := helper.ClosedMark("systemd:" + name)
	if err := os.MkdirAll(helper.ClosedDir, 0o755); err != nil {
		t.Fatal(err)
	}
	probeUnit(t, name, "[Service]\nExecStart=/bin/sleep 60\n[Install]\nWantedBy=multi-user.target\n")
	os.MkdirAll(dropInPath(name)[:strings.LastIndex(dropInPath(name), "/")], 0o755)
	if err := os.WriteFile(dropInPath(name), []byte(dropIn(name, "", true)), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(mark, nil, 0o644); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Remove(mark) })
	systemd(t, "daemon-reload")
	systemd(t, "enable", name)
	systemd(t, "start", name) // ends well, and starts nothing
	if state := systemd(t, "show", "--property=ActiveState", "--value", name); state != "inactive" {
		t.Errorf("a closed service is %s", state)
	}
}
