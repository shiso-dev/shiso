//go:build realhost

package jobs

// What only a real systemd can say: a job that ends with 75 is started again, and a mark keeps an enabled service
// from starting. Run as root, as the other tests of this tag.

import (
	"os"
	"os/exec"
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

// A job that ends with 75 is started again until it ends well, and then it rests.
func TestRealSystemdStartsAJobAgainAfter75(t *testing.T) {
	const name, flag = "shiso-probe-again.service", "/run/shiso-probe-again"
	remove := func() { os.Remove(flag); os.Remove(flag + ".2"); os.Remove(flag + ".3") }
	remove()
	t.Cleanup(remove)
	unit, service := restarts(t)
	probeUnit(t, name, unit+service+
		"ExecStart=/bin/sh -c '[ -e "+flag+".2 ] && { touch "+flag+".3; exit 0; }; [ -e "+flag+" ] && touch "+flag+".2; touch "+flag+"; exit 75'\n")
	systemd(t, "daemon-reload")
	exec.Command("systemctl", "start", "--no-block", name).Run()
	comes(t, flag+".3", "the job was not started a third time, after it ended with 75 twice")
	time.Sleep(3 * time.Second) // more than RestartSec: a job that is started again is "activating" meanwhile
	if state := systemd(t, "show", "--property=ActiveState", "--value", name); state != "inactive" {
		t.Errorf("after it ended well the job is %s", state)
	}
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
