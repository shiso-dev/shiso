import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { FieldHelp } from "./FieldHelp";

it.each([
  ["error", "lucide-circle-x"],
  ["issue", "lucide-triangle-alert"],
] as const)("a %s line has its icon and its tone", (tone, icon) => {
  const { container } = render(<FieldHelp tone={tone}>Why</FieldHelp>);
  expect(screen.getByText("Why").dataset.tone).toBe(tone);
  expect(container.querySelector("svg")?.getAttribute("class")).toContain(icon);
});

it("a hint has no icon", () => {
  const { container } = render(<FieldHelp>Hint</FieldHelp>);
  expect(container.querySelector("svg")).toBeNull();
});
