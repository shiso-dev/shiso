package jobs

import (
	"io"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

const otherOdoo = "beta.service"

// The ticks belong to one service: an order for another leaves the lines of this one.
func TestAnOrderForOneServiceLeavesTheLinesOfAnother(t *testing.T) {
	w := readyWorld(t)
	if r := w.setsUp(ticked(true, true)); result(r) != "done" {
		t.Fatal(result(r))
	}
	conf, err := helper.EditList(w.read(helper.DefaultConfig), controlList, otherOdoo, true)
	if err != nil {
		t.Fatal(err)
	}
	w.write(helper.DefaultConfig, conf)
	record := strings.Replace(w.read(linesPath), "]}", `,{"environment":41,"unit":"`+otherOdoo+`","list":"allow_units"}]}`, 1)
	w.write(linesPath, record)
	if r := w.looks(ticked(true, true)); result(r) != "nothing" {
		t.Fatal(result(r), r[deploy.Text])
	}
	w.nextNumber()
	seen := strings.Join(w.looks(ticked(false, false))[deploy.Text], "\n")
	if strings.Contains(seen, otherOdoo) || !strings.Contains(seen, odoo) {
		t.Error("the text:", seen)
	}
	if r := w.setsUp(ticked(false, false)); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, _ := w.mayBe(otherOdoo); !control || !strings.Contains(w.read(linesPath), otherOdoo) {
		t.Error("the other service's line went:", w.read(linesPath))
	}
	if control, logs := w.mayBe(odoo); control || logs {
		t.Error("its own lines stayed")
	}
}

// A typed removal ends every order that SHISO signed before it.
func TestATypedRemovalUsesUpTheOrdersBeforeIt(t *testing.T) {
	w := backupWorld(t)
	o := backupOf("prod")
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	spare := w.orderFor(o)
	w.nextNumber()
	if err := w.s.removeBackup(t.Context(), backupUnit{Name: "e41-d7"}, strings.NewReader("yes\n"), io.Discard); err != nil {
		t.Fatal(err)
	}
	st, err := w.s.readState(List{Environment: 41})
	if err != nil || st.LastNumber != w.s.now().Add(10*time.Minute).UnixMilli() {
		t.Fatal(st.LastNumber, err)
	}
	if r := w.orders(spare); result(r) == "done" {
		t.Error("the spare order counted")
	}
}
