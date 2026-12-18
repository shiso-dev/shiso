import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Button } from "react-aria-components";
import { expect, it } from "vitest";
import { HelpTip, Tooltip } from "./Tooltip";

const HELP = "Where the server is, for example a city.";

// Hover itself (a pointer resting on the icon for a moment) is proved in a real browser by
// test_a_label_with_help_shows_its_icon_and_a_tooltip; jsdom has no hover.
it("opens on keyboard focus, is linked by aria-describedby and closes on Escape", async () => {
  const user = userEvent.setup();
  render(<HelpTip text={HELP} label="Location" />);
  await user.tab();
  const tip = await screen.findByRole("tooltip");
  expect(tip.textContent).toBe(HELP);
  expect(
    screen
      .getByRole("button", { name: "Help: Location" })
      .getAttribute("aria-describedby"),
  ).toContain(tip.id);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("opens on a touch tap and closes on a tap anywhere else", async () => {
  render(
    <>
      <HelpTip text={HELP} label="Location" />
      <p>Elsewhere</p>
    </>,
  );
  const trigger = screen.getByRole("button", { name: "Help: Location" });
  fireEvent.pointerDown(trigger, { pointerType: "touch", pointerId: 1 });
  fireEvent.pointerUp(trigger, { pointerType: "touch", pointerId: 1 });
  fireEvent.click(trigger, { detail: 1 });
  expect((await screen.findByRole("tooltip")).textContent).toBe(HELP);
  fireEvent.pointerDown(screen.getByText("Elsewhere"), {
    pointerType: "touch",
    pointerId: 2,
  });
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("is the one tooltip for any focusable trigger", async () => {
  const user = userEvent.setup();
  render(
    <Tooltip content="Save (Ctrl+S)">
      <Button>Save</Button>
    </Tooltip>,
  );
  await user.tab();
  expect((await screen.findByRole("tooltip")).textContent).toBe(
    "Save (Ctrl+S)",
  );
});
