import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { ProgressTracker } from "./ProgressTracker";

it("says that a running job was asked to stop, still in the place of Running", () => {
  render(<ProgressTracker value="Cancelling" />);
  const step = screen.getByText("Cancelling").closest("li")!;
  expect(step.getAttribute("aria-current")).toBe("step");
  expect(step.getAttribute("data-tone")).toBe("info");
  expect(screen.queryByText("Running")).toBeNull();
});
