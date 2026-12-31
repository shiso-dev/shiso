import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ProgressTracker } from "./ProgressTracker";

afterEach(cleanup);

const at = (value: string, state: string, run_seconds: number | null) =>
  render(
    <ProgressTracker
      value={value}
      record={{ id: 1, state, run_seconds, passed_approval: true } as never}
    />,
  ).container;

it.each([
  ["Running", "running", 120, "for 2 min", "Running"],
  ["Running", "verifying", 20, "for under 1 min", "Running"],
  ["Cancelling", "canceling", 120, "Running for 2 min", "Cancelling"],
])(
  "pulses the step of a job that is %s",
  (value, state, seconds, words, label) => {
    const found = at(value, state, seconds);
    const step = screen.getByText(words).closest("li")!;
    expect(step.textContent).toContain(label);
    expect(step.hasAttribute("data-pulse")).toBe(true);
    expect(found.querySelectorAll("[data-pulse]")).toHaveLength(1);
  },
);

it.each([
  ["Succeeded", "succeeded", "Finished"],
  ["Failed", "failed", "Failed"],
])("says how long a %s job took, and stands still", (value, state, label) => {
  const found = at(value, state, 180);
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
  const found = at(value, state, null);
  expect(found.querySelector("[data-pulse]")).toBeNull();
  expect(found.textContent).not.toMatch(/for \S|Took/);
});

it("keeps the room of the widest word of each step", () => {
  const found = at("Running", "running", null);
  const rooms = [...found.querySelectorAll("[data-room]")].map((label) =>
    label.getAttribute("data-room")!.split("\n"),
  );
  expect(rooms).toHaveLength(4);
  expect(rooms[2]).toContain("Cancelling");
  expect(rooms[1]).toContain("Rejected");
  expect(rooms[2]).toContain("Needs attention");
});

it("says of a job that ended at once that it took under 1 min", () => {
  at("Succeeded", "succeeded", 5);
  expect(screen.getByText("Took under 1 min")).toBeTruthy();
});
