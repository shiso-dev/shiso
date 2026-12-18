import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { fields } from "./Fields";
import "./EnvironmentSummary";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: unknown }) => (
    <a href="/">{children as never}</a>
  ),
}));

function show(runtime: Record<string, unknown>) {
  const Summary = fields.get("environment_summary")!;
  render(
    <Summary
      value={{ runtime, databases: [], latest_operation: null }}
      node={{} as never}
      record={{ id: 1 }}
    />,
  );
}
it("says the version is not known instead of repeating 'unknown'", () => {
  show({ version: "unknown", edition: "unknown", id: 1, name: "odoo-main" });
  expect(screen.getByText(/No version yet/)).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/unknown/i);
});
it("shows only the known part of the version and edition", () => {
  show({ version: "18.0", edition: "unknown", id: 1, name: "odoo-main" });
  expect(document.body.textContent).toContain("odoo-main · 18.0");
  expect(document.body.textContent).not.toMatch(/unknown|not known/i);
});
