package place

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"
)

// Many modules deep below one: each folder above them is looked at once, not once for each of them.
func TestTheLookForModulesThatLieTooDeepTakesEachFolderOnce(t *testing.T) {
	below := "m" + strings.Repeat("/d", 2020)
	modules := map[string]bool{"m": true}
	for i := range 5000 {
		modules[fmt.Sprintf("%s/k%d", below, i)] = true
	}
	c := &copier{ctx: context.Background(), modules: modules}
	start := time.Now()
	ok(t, c.tooDeep())
	if took := time.Since(start); took > 5*time.Second {
		t.Errorf("took %v", took)
	}
	stopped, stop := context.WithCancel(context.Background())
	stop()
	c.ctx = stopped
	if err := c.tooDeep(); !errors.Is(err, context.Canceled) {
		t.Errorf("a stop is not noticed: %v", err)
	}
}
