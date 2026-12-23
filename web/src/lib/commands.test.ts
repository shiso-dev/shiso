import { expect, it, vi } from "vitest";
import { createCommands, navigationCommands } from "./commands";
import { recordCommands } from "./record-commands";
import type { RecordData, ViewMetadata, ViewNode } from "./view-types";

const form = {
  type: "form",
  key: "form",
  label: "Host",
  children: [
    { type: "button", key: "a", label: "Scan", action: "scan" },
    { type: "button", key: "b", label: "Revoke server", action: "revoke" },
    {
      type: "tab",
      key: "t",
      label: "More",
      children: [
        { type: "button", key: "c", label: "Delete server", action: "delete" },
        { type: "button", key: "d", label: "Scan again", action: "scan" },
      ],
    },
    { type: "field", key: "n", label: "Name" },
  ],
} as ViewNode;
const record = (actions: RecordData["actions"]): RecordData => ({
  id: 1,
  actions,
});

it("lists only the record actions the server allows, once each, and runs them by verb", () => {
  const run = vi.fn();
  const list = recordCommands(
    form,
    record({
      scan: { allowed: true },
      revoke: { allowed: false, reason: "no" },
      delete: { allowed: true },
    }),
    run,
  );
  expect(list.map((c) => c.label)).toEqual(["Scan", "Delete"]);
  list[1].run!();
  expect(run).toHaveBeenCalledWith("delete");
  expect(recordCommands(form, record(undefined), run)).toEqual([]);
});

const model = (allowed: boolean, label: string, route: string) => ({
  metadata: {
    resource: { model: `x.${label}`, route },
    form: { label },
  } as unknown as ViewMetadata,
  allowed,
});

it("offers Create only for models that allow it, by singular label", () => {
  const list = createCommands([
    model(true, "Client", "/clients"),
    model(false, "Host", "/hosts"),
    { allowed: true },
  ]);
  expect(list).toEqual([
    expect.objectContaining({
      group: "Create",
      label: "Client",
      route: "/clients/new",
    }),
  ]);
});

it("turns the (already trimmed) navigation into Go to commands", () => {
  const apps = [
    { items: [{ key: "clients", label: "Clients", route: "/clients" }] },
    { items: [] },
  ];
  expect(navigationCommands(apps)).toEqual([
    { id: "go:clients", group: "Go to", label: "Clients", route: "/clients" },
  ]);
  expect(navigationCommands([])).toEqual([]);
});

it("says which menu a Go to page is in, so two pages with one name differ", () => {
  const rows = navigationCommands([
    {
      label: "Incidents",
      items: [
        { key: "incidents", label: "Incidents", route: "/incidents" },
        {
          key: "rules",
          label: "Rules",
          route: "/alert-rules",
          section: { label: "Configuration" },
        },
      ],
    },
    {
      label: "Settings",
      items: [{ key: "roles", label: "Roles", route: "/roles" }],
    },
  ]);
  expect(rows.map((row) => row.context)).toEqual([
    "Incidents",
    "Incidents / Configuration",
    "Settings",
  ]);
});
