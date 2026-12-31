import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { FieldValue } from "./Fields";
import { ProgressTracker } from "./ProgressTracker";

afterEach(cleanup);

const at = (value: string, more: object) =>
  render(
    <ProgressTracker
      value={value}
      record={
        { id: 1, run_seconds: null, passed_approval: true, ...more } as never
      }
    />,
  ).container;
const current = (found: HTMLElement) =>
  found.querySelector('[aria-current="step"]')!;
const names = (found: HTMLElement) =>
  [...found.querySelectorAll("li > span:nth-child(2)")].map(
    (label) => label.textContent,
  );

it("shows a job that waits for its turn with the clock, and still", () => {
  const found = at("Running", { state: "running", waits_for_turn: true });
  const step = current(found);
  expect(step.querySelector(".lucide-clock")).not.toBeNull();
  expect(step.getAttribute("data-tone")).toBe("neutral");
  expect(found.querySelector("[data-pulse]")).toBeNull();
});

it("marks a running job with the sign lists and cards use", () => {
  const found = at("Running", { state: "running" });
  expect(current(found).querySelector(".lucide-refresh-cw")).not.toBeNull();
});

it("has no approval step where no approval is needed", () => {
  const found = at("Cancelled", { state: "canceled", skips_approval: true });
  expect(names(found)).toEqual(["Requested", "Cancelled", "Finished"]);
});

it("says of a step that has not started that it has not", () => {
  render(
    <FieldValue
      node={
        {
          type: "field",
          key: "f",
          field: "f",
          label: "Steps",
          widget: "timeline",
        } as never
      }
      record={{ id: 1, f: [{ title: "Start backup", issued_at: null }] }}
    />,
  );
  expect(screen.getByText("Not started yet")).toBeTruthy();
});
