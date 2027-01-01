package jobs

import (
	"io"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
)

// The transfer job comes with a backup's set-up, so its typed removal ends the orders signed before it too.
func TestATypedRemovalOfATransferJobUsesUpTheOrdersBeforeIt(t *testing.T) {
	w := backupWorld(t)
	o := backupOf("prod")
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	o.Seen = setup.Sum([]string{"a text"}) // without one an order is refused for that alone
	spare := w.orderFor(o)
	w.nextNumber()
	if err := w.s.removeTransfer(t.Context(), "41", strings.NewReader("yes\n"), io.Discard); err != nil {
		t.Fatal(err)
	}
	st, err := w.s.readState(List{Environment: 41})
	if err != nil || st.LastNumber != w.s.now().Add(10*time.Minute).UnixMilli() {
		t.Error("the number of the last order:", st.LastNumber, err)
	}
	if r := w.orders(spare); !strings.Contains(result(r), "old_number") || w.has(transferE41) {
		t.Error("the spare order:", result(r))
	}
}
