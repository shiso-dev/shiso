import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { StartData } from "../../api/start-data";
import type { RecordData, ViewMetadata } from "../../lib/view-types";

// Who may read an open incident and not take it over reads one quiet line where the button would
// stand. The server marks such a refusal `quiet`; no disabled button.

const REFUSAL =
  "Only people with the permission Take over incidents can acknowledge this.";
const data: StartData = {
  ...startData,
  navigation: {
    ...startData.navigation,
    apps: [
      ...startData.navigation.apps,
      {
        key: "monitoring.menu_monitoring",
        label: "Monitoring",
        items: [
          {
            key: "monitoring.menu_incidents",
            label: "Incidents",
            route: "/incidents",
            action: {
              type: "window" as const,
              model: "monitoring.Incident",
              views: ["list", "form"],
              parameters: {},
            },
          },
        ],
      },
    ],
  },
};
const metadata: ViewMetadata = {
  hash: "incident",
  resource: {
    model: "monitoring.Incident",
    endpoint: "/api/v1/models/monitoring.incident/",
    route: "/incidents",
    label: "Incidents",
  },
  create: { allowed: false },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Incidents",
    children: [
      { type: "field", key: "subject", field: "subject", label: "Incident" },
    ],
  },
  form: {
    type: "form",
    key: "form",
    label: "Incident",
    title: "subject",
    children: [
      {
        type: "header",
        key: "header",
        label: "Header",
        children: [
          {
            type: "button",
            key: "acknowledge",
            action: "acknowledge",
            label: "Acknowledge",
            dialog: "operation", // as monitoring_incident_views.xml declares it (P8: the dialog comes from the XML)
          },
        ],
      },
      {
        type: "group",
        key: "details",
        label: "Incident",
        children: [
          { type: "field", key: "state", field: "state", label: "State" },
        ],
      },
    ],
  },
};
let record: RecordData;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["subject"] }));
      return new Response(
        JSON.stringify(
          url.pathname.includes("/views/")
            ? metadata
            : /monitoring\.incident\/7$/.test(url.pathname)
              ? record
              : { count: 1, next: null, previous: null, results: [record] },
        ),
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

async function open(acknowledge: Record<string, unknown>) {
  record = {
    id: 7,
    subject: "Acme live: service stopped",
    state: "open",
    actions: { acknowledge },
  } as unknown as RecordData;
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/incidents/7"] }),
  );
  render(<App startData={data} router={router} />);
  await screen.findByRole("heading", {
    name: "Acme live: service stopped",
    level: 1,
  });
}

it("says in one line why the incident cannot be acknowledged", async () => {
  await open({ allowed: false, reason: REFUSAL, hidden: true, quiet: true });
  expect(await screen.findByText(REFUSAL)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull();
});

it("shows the button and no line to who may take it over", async () => {
  await open({ allowed: true });
  expect(screen.getByRole("button", { name: "Acknowledge" })).toBeTruthy();
  expect(screen.queryByText(REFUSAL)).toBeNull();
});

it("stays silent for a hidden refusal the server did not mark quiet", async () => {
  await open({ allowed: false, reason: "Not for you.", hidden: true });
  expect(screen.queryByText("Not for you.")).toBeNull();
});
