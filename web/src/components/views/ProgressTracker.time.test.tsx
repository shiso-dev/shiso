import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ProgressTracker } from "./ProgressTracker";

afterEach(cleanup);

const at = (value: string, state: string, run_time: string) =>
  render(
    <ProgressTracker
      value={value}
      record={{ id: 1, state, run_time, passed_approval: true } as never}
    />,
  ).container;

it.each([
  ["Running", "running", "Running for 2 min", "Running"],
  ["Running", "verifying", "Running for 2 min", "Running"],
  ["Cancelling", "canceling", "Running for 2 min", "Cancelling"],
])("pulses the step of a job that is %s", (value, state, words, label) => {
  const found = at(value, state, words);
  const step = screen.getByText(words).closest("li")!;
  expect(step.textContent).toContain(label);
  expect(step.hasAttribute("data-pulse")).toBe(true);
  expect(found.querySelectorAll("[data-pulse]")).toHaveLength(1);
});

it.each([
  ["Succeeded", "succeeded", "Finished"],
  ["Failed", "failed", "Failed"],
])("says how long a %s job took, and stands still", (value, state, label) => {
  const found = at(value, state, "Took 3 min");
  const step = screen.getByText("Took 3 min").closest("li")!;
  expect(step.textContent).toContain(label);
  expect(found.querySelector("[data-pulse]")).toBeNull();
});

it.each([
  ["Queued", "queued"],
  ["Waiting for approval", "waiting_for_approval"],
  ["Running", "running"], // waits for its turn, or ran before the times were kept
  ["Cancelled", "canceled"],
  ["Needs attention", "needs_attention"],
])("shows no time and no movement for %s without one", (value, state) => {
  const found = at(value, state, "");
  expect(found.querySelector("[data-pulse]")).toBeNull();
  expect(found.textContent).not.toMatch(/Running for|Took/);
});

it("keeps the room of the bold word", () => {
  const found = at("Running", "running", "");
  const labels = [...found.querySelectorAll("[data-word]")];
  expect(labels.map((label) => label.getAttribute("data-word"))).toEqual(
    labels.map((label) => label.textContent),
  );
  expect(labels).toHaveLength(4);
});
