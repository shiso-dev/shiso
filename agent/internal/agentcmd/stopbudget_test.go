package agentcmd

import (
	"os"
	"regexp"
	"strconv"
	"testing"
	"time"
)

// The worst-case stop (rotation, task grace, final report) fits inside systemd's stop timeout with a margin.
func TestTheStopTimeoutCoversTheWholeStopBudget(t *testing.T) {
	text, err := os.ReadFile(installScript)
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`(?m)^TimeoutStopSec=(\d+)$`).FindSubmatch(text)
	if m == nil {
		t.Fatal("install.sh sets no TimeoutStopSec in whole seconds")
	}
	n, _ := strconv.Atoi(string(m[1]))
	if got, need := time.Duration(n)*time.Second, stopBudget()+10*time.Second; got < need {
		t.Fatalf("TimeoutStopSec = %v, need at least %v (stop budget %v plus margin)", got, need, stopBudget())
	}
}
