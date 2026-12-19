import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { SeriesChart } from "./SeriesChart";

const points = [
  { at: "2026-12-17T10:00:00Z", value: 30 },
  { at: "2026-12-17T10:01:00Z", value: null },
  { at: "2026-12-17T10:02:00Z", value: 50 },
  { at: "2026-12-17T10:03:00Z", value: 70 },
];

it("breaks the line at a gap and never draws the gap as zero", () => {
  const { container } = render(
    <SeriesChart points={points} label="Response time" unit="ms" />,
  );
  expect(container.querySelectorAll("circle")).toHaveLength(1);
  expect(container.querySelectorAll("polyline")).toHaveLength(1);
  expect(screen.getByText("no reading")).toBeTruthy();
});

it("gives assistive technology a summary and a table of the readings", () => {
  render(<SeriesChart points={points} label="Response time" unit="ms" />);
  expect(
    screen.getByRole("img", {
      name: /lowest 30 ms, highest 70 ms, latest 70 ms/,
    }),
  ).toBeTruthy();
  expect(screen.getAllByRole("row")).toHaveLength(points.length + 1);
});

it("says so when a range has no readings", () => {
  render(
    <SeriesChart
      points={[{ at: "2026-12-17T10:00:00Z", value: null }]}
      label="Response time"
      unit="ms"
    />,
  );
  expect(screen.getByText(/no readings in this range/)).toBeTruthy();
});
