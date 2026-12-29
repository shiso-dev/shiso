import { useState } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import { DialogHeader, DialogShell } from "./DialogFrame";

afterEach(cleanup);

/** A menu closes some frames before it gives the focus back: a window can be drawn in between. */
function Page() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        onClick={(event) => {
          event.currentTarget.blur();
          setOpen(true);
        }}
      >
        Opener
      </button>
      {open && (
        <DialogShell close={() => setOpen(false)}>
          <DialogHeader title="Window" close={() => setOpen(false)} />
        </DialogShell>
      )}
    </>
  );
}

it("a window drawn while nothing has the focus gives it back to where it was", async () => {
  const user = userEvent.setup();
  render(<Page />);
  await user.click(screen.getByRole("button", { name: "Opener" }));
  await user.click(screen.getByRole("button", { name: "Close" }));
  await act(() => new Promise((done) => requestAnimationFrame(done)));
  expect(document.activeElement?.textContent).toBe("Opener");
});
