import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ProgressTracker } from "./ProgressTracker";

afterEach(cleanup);

const OPERATION = ["Requested", "Approval", "Running", "Finished"];
const INCIDENT = ["open", "acknowledged", "recovered"];
const LOOKS = {
  open: { label: "Open", tone: "danger", icon: "warning" },
  acknowledged: { label: "Acknowledged", tone: "warning", icon: "clock" },
  recovered: { label: "Recovered", tone: "success", icon: "check" },
};

function steps(value: string) {
  const { container } = render(
    <ProgressTracker value={value} stages={INCIDENT} looks={LOOKS} />,
  );
  return [...container.querySelectorAll("li")].map((li) => ({
    label: li.querySelector("span:nth-child(2)")?.textContent,
    state: li.dataset.state,
    tone: li.dataset.tone,
  }));
}

it.each([
  ["open", ["current", "not started", "not started"], "danger"],
  ["acknowledged", ["done", "current", "not started"], "warning"],
])("marks the %s step of an incident", (value, states, tone) => {
  const found = steps(value);
  expect(found.map((step) => step.label)).toEqual([
    "Open",
    "Acknowledged",
    "Recovered",
  ]);
  expect(found.map((step) => step.state)).toEqual(states);
  expect(found.find((step) => step.state === "current")?.tone).toBe(tone);
});

it("counts Recovered, the last stage, as done", () => {
  expect(steps("recovered").map((step) => step.state)).toEqual([
    "done",
    "done",
    "done",
  ]);
  // still the current step, the one a phone keeps the word of
  expect(
    document.querySelector('li[aria-current="step"]')?.textContent,
  ).toContain("Recovered");
});

it("never shows an unknown value as recovered", () => {
  expect(steps("stopped").map((step) => step.state)).toEqual([
    "not started",
    "not started",
    "not started",
  ]);
});

// The stages the operation form declares change nothing: "Running" is one of its words too.
it.each([
  "Queued",
  "Waiting for approval",
  "Rejected",
  "Running",
  "Cancelling",
  "Failed",
  "Cancelled",
  "Needs attention",
  "Succeeded",
])("keeps the operation's tracker for %s", (value) => {
  const own = render(<ProgressTracker value={value} />).container.innerHTML;
  cleanup();
  const declared = render(<ProgressTracker value={value} stages={OPERATION} />)
    .container.innerHTML;
  expect(declared).toBe(own);
});

it("says that a running job was asked to stop, still in the place of Running", () => {
  render(<ProgressTracker value="Cancelling" />);
  const step = screen.getByText("Cancelling").closest("li")!;
  expect(step.getAttribute("aria-current")).toBe("step");
  expect(step.getAttribute("data-tone")).toBe("info");
  expect(screen.queryByText("Running")).toBeNull();
});

it.each([
  [false, ["done", "current", "not started", "not started"], "Requested"],
  [true, ["done", "done", "current", "not started"], "Approval"],
])(
  "stops a cancelled operation where it ended (past its approval: %s)",
  (passed_approval, states, before) => {
    render(
      <ProgressTracker
        value="Cancelled"
        record={{ id: 1, passed_approval } as never}
      />,
    );
    const steps = screen.getAllByRole("listitem");
    expect(steps.map((step) => step.dataset.state)).toEqual(states);
    const ended = screen.getByText("Cancelled").closest("li")!;
    expect(ended.dataset.tone).toBe("neutral");
    expect(ended.previousElementSibling!.textContent).toContain(before);
  },
);
