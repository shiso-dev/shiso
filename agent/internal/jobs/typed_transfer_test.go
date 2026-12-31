package jobs

import (
	"io"
	"strings"
	"testing"
)

// The transfer job comes with a backup's set-up, so its typed removal ends the orders signed before it too.
func TestATypedRemovalOfATransferJobUsesUpTheOrdersBeforeIt(t *testing.T) {
	w := backupWorld(t)
	o := backupOf("prod")
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	spare := w.orderFor(o)
	w.nextNumber()
	if err := w.s.removeTransfer(t.Context(), "41", strings.NewReader("yes\n"), io.Discard); err != nil {
		t.Fatal(err)
	}
	if r := w.orders(spare); result(r) == "done" || w.has(transferE41) {
		t.Error("the spare order counted")
	}
}
