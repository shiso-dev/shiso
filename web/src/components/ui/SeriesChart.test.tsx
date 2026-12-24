import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { SeriesChart } from "./SeriesChart";

const points = [
  { at: "2026-12-17T10:00:00Z", value: 30 },
  { at: "2026-12-17T10:01:00Z", value: null },
  { at: "2026-12-17T10:02:00Z", value: 50 },
  { at: "2026-12-17T10:03:00Z", value: 75 },
];
const words = {
  label: "Response time",
  format: (value: number) => `${value} ms`,
  top: () => 100,
};

it("breaks the line at a gap and never draws the gap as zero", () => {
  const { container } = render(<SeriesChart points={points} {...words} />);
  expect(container.querySelectorAll("circle")).toHaveLength(1);
  expect(container.querySelectorAll("polyline")).toHaveLength(1);
  expect(screen.getByText("no reading")).toBeTruthy();
});

it("starts at zero, so a small change does not look like a big one", () => {
  const { container } = render(<SeriesChart points={points} {...words} />);
  const line = container.querySelector("polyline")!.getAttribute("points")!;
  expect(line.split(" ").map((p) => p.split(",")[1])).toEqual(["50", "25"]);
  expect(screen.getByText("0")).toBeTruthy();
});

it("gives assistive technology a summary and a table of the readings", () => {
  render(<SeriesChart points={points} {...words} />);
  expect(
    screen.getByRole("img", {
      name: /lowest 30 ms, highest 75 ms, latest 75 ms/,
    }),
  ).toBeTruthy();
  expect(screen.getAllByRole("row")).toHaveLength(points.length + 1);
});

it("says so when a range has no readings", () => {
  render(
    <SeriesChart
      points={[{ at: "2026-12-17T10:00:00Z", value: null }]}
      {...words}
    />,
  );
  expect(screen.getByText(/No readings in this time/)).toBeTruthy();
});
