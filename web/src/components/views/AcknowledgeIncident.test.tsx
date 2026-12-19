import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { StartData } from "../../api/start-data";
import type { RecordData, ViewMetadata } from "../../lib/view-types";

// M06-3: an incident's form declares an Acknowledge button; clicking it asks for one note (owner
// choices Q17) and posts it to the incident's acknowledge action. The test goes through the whole
// record page, so the builder may reach it with an XML action and a form or with one small dialog.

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
let writeError: unknown;
let writes: { path: string; method: string; body: unknown }[];
beforeAll(warmViews, 60_000);
beforeEach(() => {
  record = {
    id: 7,
    subject: "Acme live: service stopped",
    state: "open",
    actions: { acknowledge: { allowed: true } },
  };
  writeError = undefined;
  writes = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL, options?: RequestInit) => {
      const url = new URL(input.toString());
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["subject"] }));
      const method = options?.method ?? "GET";
      if (method !== "GET") {
        writes.push({
          path: url.pathname,
          method,
          body: options?.body ? JSON.parse(String(options.body)) : undefined,
        });
        if (writeError !== undefined)
          return new Response(JSON.stringify(writeError), { status: 400 });
        record = { ...record, state: "acknowledged" };
        return new Response(JSON.stringify(record));
      }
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
function mount() {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/incidents/7"] }),
  );
  render(<App startData={data} router={router} />);
  return userEvent.setup();
}
async function openDialog(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByRole("heading", {
    name: "Acme live: service stopped",
    level: 1,
  });
  await user.click(screen.getByRole("button", { name: "Acknowledge" }));
  return await screen.findByRole("dialog");
}
const confirm = (dialog: HTMLElement) =>
  Array.from(dialog.querySelectorAll("button")).find(
    (button) => button.textContent === "Acknowledge",
  )!;

it("asks for a note before anything is sent", async () => {
  const user = mount();
  const dialog = await openDialog(user);
  await user.click(confirm(dialog));
  expect(writes).toEqual([]);
  expect(screen.getByText("Write the note.")).toBeTruthy();
});

it("posts the trimmed note to the incident's acknowledge action and closes", async () => {
  const user = mount();
  const dialog = await openDialog(user);
  await user.type(
    screen.getByRole("textbox", { name: /Note/ }),
    "  Restarting at noon  ",
  );
  await user.click(confirm(dialog));
  await waitFor(() =>
    expect(writes).toEqual([
      {
        path: "/api/v1/models/monitoring.incident/7/actions/acknowledge",
        method: "POST",
        body: { note: "Restarting at noon" },
      },
    ]),
  );
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("shows the server's refusal of the note in the dialog and keeps it open", async () => {
  writeError = { note: ["Write 1 to 500 characters."] };
  const user = mount();
  const dialog = await openDialog(user);
  await user.type(screen.getByRole("textbox", { name: /Note/ }), "x");
  await user.click(confirm(dialog));
  expect(await screen.findByText(/Write 1 to 500 characters/)).toBeTruthy();
  expect(screen.getByRole("dialog")).toBeTruthy();
});
