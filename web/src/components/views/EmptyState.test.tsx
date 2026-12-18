import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { EmptyState } from "./EmptyState";

it("says what is missing with the shared icon, and marks a search that excludes everything", () => {
  const { rerender, container } = render(
    <EmptyState>No servers yet.</EmptyState>,
  );
  expect(screen.getByText("No servers yet.").hasAttribute("data-match")).toBe(
    false,
  );
  expect(container.querySelector("svg")).toBeTruthy();
  rerender(<EmptyState match>No servers match these filters.</EmptyState>);
  expect(
    screen.getByText("No servers match these filters.").dataset.match,
  ).toBe("true");
});
