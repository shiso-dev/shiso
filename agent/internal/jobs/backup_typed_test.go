package jobs

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

func TestTheBackupIsNoLongerTyped(t *testing.T) {
	err := Command(context.Background(), []string{"allow", "backup", "--name", "a"}, strings.NewReader(""), &bytes.Buffer{})
	if err == nil || err.Error() != usage || strings.Contains(usage, "allow backup") || !strings.Contains(usage, "remove backup") {
		t.Error(err)
	}
}
