import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ProgressTracker } from "./ProgressTracker";

afterEach(cleanup);

const STAGES = ["open", "acknowledged", "recovered"];

function states(value: string, record: Record<string, unknown>) {
  const { container } = render(
    <ProgressTracker value={value} stages={STAGES} record={record as never} />,
  );
  return [...container.querySelectorAll("li")].map((li) => [
    li.dataset.state,
    li.querySelectorAll("svg").length,
  ]);
}

it("gives no tick to a step nobody took", () => {
  expect(states("recovered", { acknowledged_at: null })).toEqual([
    ["done", 1],
    ["not started", 0],
    ["done", 1],
  ]);
});

it("keeps the tick of a step that was taken", () => {
  const taken = states("recovered", { acknowledged_at: "2026-12-24T10:00Z" });
  expect(taken.map(([state]) => state)).toEqual(["done", "done", "done"]);
});

it("never skips the current step", () => {
  expect(states("acknowledged", { acknowledged_at: null })[1][0]).toBe(
    "current",
  );
});
