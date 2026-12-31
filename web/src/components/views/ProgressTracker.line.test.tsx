import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ProgressTracker } from "./ProgressTracker";

afterEach(cleanup);

const current = (value: string, more: object) =>
  render(
    <ProgressTracker
      value={value}
      record={
        { id: 1, run_seconds: null, passed_approval: true, ...more } as never
      }
    />,
  ).container.querySelector('[aria-current="step"]')!;
const word = (step: Element) => step.children[1].textContent;

it("says Waiting, not Running, while a job waits for its turn", () => {
  const step = current("Running", { state: "running", waits_for_turn: true });
  expect(word(step)).toBe("Waiting");
});

it("says Running from its turn on", () => {
  const step = current("Running", { state: "running", waits_for_turn: false });
  expect(word(step)).toBe("Running");
});

it("marks a cancelled operation in grey, as lists do", () => {
  const step = current("Cancelled", { state: "canceled" });
  expect(step.getAttribute("data-tone")).toBe("neutral");
  expect(step.querySelector(".lucide-x")).not.toBeNull();
});
