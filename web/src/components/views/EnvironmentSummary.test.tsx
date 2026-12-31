import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { fields } from "./Fields";
import "./EnvironmentSummary";

// Every record link goes through the shared RecordLink, which carries the breadcrumb trail.
vi.mock("./RecordLink", () => ({
  RecordLink: ({ to, label }: { to: string; label: string }) => (
    <a href={to} data-record-link>
      {label}
    </a>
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
it("opens the latest operation and the databases through the shared record link", () => {
  const Summary = fields.get("environment_summary")!;
  render(
    <Summary
      value={{
        runtime: {
          version: "18.0",
          id: 1,
          name: "odoo-main",
          host: 5,
          host_name: "srv",
        },
        databases: [{ id: 2, name: "main", host: 5 }],
        latest_operation: { id: 9, summary: "Backup", status: "succeeded" },
      }}
      node={{} as never}
      record={{ id: 1 }}
    />,
  );
  const links = [...document.querySelectorAll("[data-record-link]")];
  expect(links.map((a) => a.getAttribute("href"))).toEqual([
    "/hosts/5?view=workspace&child=2",
    "/operations/9",
  ]);
});
it("names the server and the runtime once: no Host row, no runtime link (Runs on has it)", () => {
  show({
    version: "18.0",
    id: 1,
    name: "odoo-main",
    host: 5,
    host_name: "srv",
  });
  expect(screen.queryByText("Host")).toBeNull();
  expect(document.querySelector("[data-record-link]")).toBeNull();
});
it("keeps the comma behind a name, so that no line begins with one", () => {
  const Summary = fields.get("environment_summary")!;
  const databases = [
    { id: 2, name: "acme" },
    { id: 3, name: "beta" },
  ];
  render(
    <Summary
      value={{ runtime: {}, databases, latest_operation: null }}
      node={{} as never}
      record={{ id: 1 }}
    />,
  );
  const names = [...document.querySelectorAll("dd span")];
  expect(names.map((one) => one.textContent)).toEqual(["acme,", "beta"]);
});
it("says nothing of operations where there is none to open", () => {
  show({ version: "18.0", id: 1, name: "odoo-main" });
  expect(screen.queryByText("Latest operation")).toBeNull();
  expect(screen.queryByText("No operations yet")).toBeNull();
});
