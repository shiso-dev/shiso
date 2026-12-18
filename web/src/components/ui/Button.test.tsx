import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { DONE_MS } from "../../lib/limits";
import { Button, type ButtonKind } from "./Button";

const KINDS: ButtonKind[] = [
  "primary",
  "secondary",
  "ghost",
  "danger",
  "danger-soft",
  "link",
];
afterEach(() => vi.useRealTimers());

it.each(KINDS)("a %s button carries its type for the shared rules", (kind) => {
  render(<Button kind={kind}>Go</Button>);
  expect(screen.getByRole("button", { name: "Go" }).dataset.kind).toBe(kind);
});

it("loading keeps the label in place (so the width) and ignores presses", async () => {
  const press = vi.fn();
  render(
    <Button loading onPress={press}>
      Adopt
    </Button>,
  );
  const button = screen.getByRole("button");
  expect(button.dataset.loading).toBe("true");
  expect(button.getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByText("Adopt")).toBeTruthy(); // still in the tree, only covered
  await userEvent.setup().click(button);
  expect(press).not.toHaveBeenCalled();
});

it("done shows the past-tense label and reverts after a moment", () => {
  vi.useFakeTimers();
  render(
    <Button done doneLabel="Adopted">
      Adopt
    </Button>,
  );
  const button = screen.getByRole("button");
  expect(button.dataset.done).toBe("true");
  act(() => void vi.advanceTimersByTime(DONE_MS + 1));
  expect(button.dataset.done).toBeUndefined();
});

it("done stays when the caller keeps it", () => {
  vi.useFakeTimers();
  render(
    <Button done keepDone doneLabel="Adopted">
      Adopt
    </Button>,
  );
  act(() => void vi.advanceTimersByTime(DONE_MS * 10));
  expect(screen.getByRole("button").dataset.done).toBe("true");
});

it("an icon-only and a link button take their own shape", () => {
  render(
    <>
      <Button iconOnly kind="ghost" icon="plus">
        Add
      </Button>
      <Button kind="link">Copy link</Button>
    </>,
  );
  expect(screen.getByRole("button", { name: "Add" }).className).toMatch(
    /iconButton/,
  );
  expect(screen.getByRole("button", { name: "Copy link" }).className).toMatch(
    /textButton/,
  );
});
