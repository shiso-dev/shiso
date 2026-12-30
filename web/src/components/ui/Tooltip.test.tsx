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

it("closes on a second tap", async () => {
  render(<HelpTip text={HELP} label="Location" />);
  const trigger = screen.getByRole("button", { name: "Help: Location" });
  const tap = () => {
    fireEvent.pointerDown(trigger, { pointerType: "touch", pointerId: 1 });
    fireEvent.pointerUp(trigger, { pointerType: "touch", pointerId: 1 });
    fireEvent.click(trigger, { detail: 1 });
  };
  tap();
  await screen.findByRole("tooltip");
  tap();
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

const LINES =
  "What it says.\nHealthy: it answers.\nLast check: offline: no report.";

it("draws a help of several lines as a list of words and meanings", async () => {
  const user = userEvent.setup();
  render(<HelpTip text={LINES} label="Status" />);
  await user.tab();
  const tip = await screen.findByRole("tooltip");
  const items = [...tip.querySelectorAll("li")];
  expect(items.map((li) => li.textContent)).toEqual(LINES.split("\n"));
  expect(items.map((li) => li.querySelector("strong")?.textContent)).toEqual([
    undefined,
    "Healthy:",
    "Last check: offline:",
  ]);
});

it("keeps the window open for arrow keys and a tap inside it", async () => {
  const user = userEvent.setup();
  render(<HelpTip text={LINES} label="Status" />);
  await user.tab();
  const tip = await screen.findByRole("tooltip");
  Object.defineProperty(tip, "scrollHeight", { value: 400 });
  await user.keyboard("{ArrowDown}{ArrowDown}");
  expect(tip.scrollTop).toBe(80);
  expect(screen.queryByRole("tooltip")).not.toBeNull();
  fireEvent.pointerDown(tip, { pointerType: "touch", pointerId: 3 });
  expect(screen.queryByRole("tooltip")).not.toBeNull();
});

// react-aria's own Escape listener misses on a list that was just loaded (its trigger ref is
// still empty), so the help closes it itself and nothing behind it hears the key
it("closes on Escape itself and lets nothing behind it hear the key", async () => {
  const user = userEvent.setup();
  const heard: string[] = [];
  const hear = (event: KeyboardEvent) => heard.push(event.key);
  render(<HelpTip text={LINES} label="Status" />);
  await user.tab();
  await screen.findByRole("tooltip");
  document.addEventListener("keydown", hear);
  await user.keyboard("{Escape}");
  document.removeEventListener("keydown", hear);
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(heard).toEqual([]);
});

it.each([
  [LINES, true, "right"],
  [LINES, false, "top"],
  [HELP, true, "top"],
])("stands beside a long help when there is room", async (text, wide, side) => {
  const user = userEvent.setup();
  const before = window.matchMedia;
  window.matchMedia = () => ({ matches: wide }) as MediaQueryList;
  render(<HelpTip text={text} label="Status" />);
  await user.tab();
  const tip = await screen.findByRole("tooltip");
  window.matchMedia = before;
  expect(tip.getAttribute("data-placement")).toBe(side);
});
