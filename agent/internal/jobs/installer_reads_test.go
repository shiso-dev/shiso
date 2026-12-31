package jobs

import (
	"strings"
	"testing"
)

// install.sh reads the keys of the yes in this form, with sed (yes_has_key).
func TestTheFormInWhichTheInstallerReadsTheKeys(t *testing.T) {
	const key = "+/8AAQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0="
	if text := (yes{Keys: []string{key}}).text(); !strings.Contains(text, `"approval_keys":["`+key+`"]`) {
		t.Error(text)
	}
}
