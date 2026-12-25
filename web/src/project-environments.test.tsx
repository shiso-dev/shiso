// A project opens on the table of its environments, worst first.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "./App";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import type { ViewMetadata } from "./lib/view-types";

const environment = {
  model: "tenancy.Environment",
  route: "/environments",
  endpoint: "/api/v1/models/tenancy.environment/",
  label: "Environments",
};
const name = {
  type: "field",
  key: "name",
  field: "name",
  label: "Environment",
};
const columns = [
  name,
  {
    type: "field",
    key: "health_status",
    field: "health_status",
    label: "Status",
    widget: "status",
    help: "Healthy: it answers.",
    looks: {},
  },
  {
    type: "field",
    key: "open_incidents",
    field: "open_incidents",
    label: "Incidents",
    widget: "number",
    route: "/environments",
    reference_id: "id",
    tab: "incidents_tab",
  },
];
const base = {
  create: { allowed: false, reason: "No." },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
};
const projectViews = {
  ...base,
  hash: "project",
  list: { type: "list", key: "l", label: "Projects", children: [name] },
  form: {
    type: "form",
    key: "f",
    label: "Project",
    title: "name",
    children: [
      {
        type: "tab",
        key: "environments",
        label: "Environments",
        children: [
          {
            type: "field",
            key: "id.environments",
            field: "id",
            label: "Environments",
            widget: "related_records",
            route: "/environments",
            target_filter: "project",
            ordering: "name",
            table: true,
            rank: "problem",
            related: {
              endpoint: environment.endpoint,
              label: "Environments",
              card: { title: "name", statuses: "", time: "", looks: {} },
              list: {
                type: "list",
                key: "environments.list",
                label: "Environments",
                children: columns,
              },
            },
          },
        ],
      },
    ],
  },
  workspace: {
    model: "tenancy.Environment",
    parent_filter: "project",
    group_by: "kind",
    title: "name",
    problem: "problem",
    rank: "",
    groups: ["staging"],
    show_empty_groups: true,
    group_icons: {},
    item_icon: "",
    create_in_group: false,
    landing: "",
    scan_group: "",
    more_group: "",
    more_action: "",
    more_label: "",
    more_after: 0,
    resource: environment,
  },
} as unknown as ViewMetadata;
const tab = (key: string) => ({
  type: "tab",
  key,
  label: key[0].toUpperCase() + key.slice(1),
  children: [
    { type: "field", key: `${key}_text`, field: `${key}_text`, label: "Text" },
  ],
});
const environmentViews = {
  ...base,
  hash: "environment",
  list: {
    type: "list",
    key: "environments.list",
    label: "Environments",
    children: columns,
  },
  form: {
    type: "form",
    key: "ef",
    label: "Environment",
    title: "name",
    children: [
      {
        type: "header",
        key: "header",
        label: "",
        children: [
          {
            type: "field",
            key: "alert",
            field: "alert",
            label: "",
            widget: "problem_line",
          },
        ],
      },
      tab("summary"),
      tab("logs"),
      tab("incidents_tab"),
    ],
  },
} as unknown as ViewMetadata;
const openIncident = { label: "Open incident", rank: 0, tone: "danger" };
const outOfDate = { label: "Out of date", rank: 1, tone: "warning" };
const rows = [
  {
    id: 1,
    name: "Alpha",
    kind: "staging",
    problem: null,
    health_status: "Server disk 97 % full",
    health_status_look: {
      label: "Server disk 97 % full",
      tone: "warning",
      icon: "warning",
    },
  },
  { id: 2, name: "Bravo", kind: "staging", problem: outOfDate },
  {
    id: 3,
    name: "Charlie",
    kind: "staging",
    problem: openIncident,
    open_incidents: 1,
  },
  { id: 4, name: "Delta", kind: "staging", problem: null },
];
const records: Record<string, object> = {
  1: {
    ...rows[0],
    logs_text: "log of Alpha",
    summary_text: "about Alpha",
    incidents_tab_text: "none",
    alert: {
      tone: "warning",
      icon: "warning",
      text: "Disk of its server: 96 % used",
      href: null,
      more: 0,
      tab: "",
    },
  },
  3: {
    ...rows[2],
    logs_text: "log of Charlie",
    summary_text: "about Charlie",
    incidents_tab_text: "three",
    alert: {
      tone: "danger",
      icon: "cross",
      text: "Odoo stopped answering",
      href: "/incidents/9",
      more: 2,
      tab: "incidents_tab",
    },
  },
  // Delta has no log: the tab is not there for it
  4: {
    ...rows[3],
    summary_text: "about Delta",
    incidents_tab_text: "none",
    alert: null,
  },
};
const reply = (value: unknown) =>
  new Response(JSON.stringify(value), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });

// the list answers in two pages, the worst row on the second
let listed = rows;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  listed = rows;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      const path = url.pathname;
      if (path.includes("/view-preferences/")) return reply({ columns: [] });
      if (path.endsWith("/views/projects")) return reply(projectViews);
      if (path.includes("/views/")) return reply(environmentViews);
      if (path.endsWith("tenancy.project/1"))
        return reply({ id: 1, name: "Shop", actions: {} });
      const one = path.match(/environment\/(\d+)$/);
      if (one) return reply({ ...records[one[1]], actions: {} });
      const second = url.searchParams.has("cursor");
      url.searchParams.set("cursor", "2");
      return reply({
        count: listed.length,
        next: second ? null : url.toString(),
        previous: null,
        results: second ? listed.slice(-2) : listed.slice(0, -2),
      });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function open(path: string) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }));
  render(<App startData={startData} router={router} />);
  return { router, user: userEvent.setup() };
}
it("opens a project on the table of its environments, worst first", async () => {
  open("/projects/1?view=workspace");
  const table = await screen.findByRole("grid", { name: "Environments" });
  const names = within(table)
    .getAllByRole("rowheader")
    .map((cell) => within(cell).getByRole("link").textContent);
  expect(names).toEqual(["Charlie", "Bravo", "Alpha", "Delta"]);
  expect(
    within(table).getByRole("columnheader", { name: /Incidents/ }),
  ).toBeTruthy();
  // all of them are shown: nothing more to view
  expect(screen.queryByRole("link", { name: "View all" })).toBeNull();
});

it("says how many it shows of how many, and only then offers all", async () => {
  listed = [
    ...Array.from({ length: 101 }, (_, i) => ({
      id: 100 + i,
      name: `Fine ${i}`,
      kind: "staging",
      problem: null,
    })),
    rows[2],
    rows[3],
  ];
  open("/projects/1?view=workspace");
  const all = await screen.findByRole("link", { name: "View all" });
  expect(all.parentElement!.textContent).toContain("100 of 103");
}, 60_000); // a hundred rows and more take jsdom a while

it("explains Status, links the number to the incidents and tones a replaced word", async () => {
  open("/projects/1?view=workspace");
  const table = await screen.findByRole("grid", { name: "Environments" });
  // at the head, and beside the word of each phone card, which jsdom does not hide
  const head = within(table).getByRole("columnheader", { name: /Status/ });
  expect(
    within(head).getByRole("button", { name: "Help: Status" }),
  ).toBeTruthy();
  const count = within(table).getByRole("link", { name: "1" });
  expect(count.getAttribute("href")).toBe("/environments/3#tab=incidents_tab");
  const word = within(table).getByText("Server disk 97 % full");
  expect(word.closest("[data-tone]")!.getAttribute("data-tone")).toBe(
    "warning",
  );
});

it("opens another environment at the top, also with a tab in the address", async () => {
  const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  const { user } = open("/projects/1?view=workspace&child=1#tab=logs");
  expect(await screen.findByText("log of Alpha")).toBeTruthy();
  scroll.mockClear();
  await user.click(paneLink("Charlie"));
  expect(await screen.findByText("log of Charlie")).toBeTruthy();
  await vi.waitFor(() => expect(scroll).toHaveBeenCalledWith(0, 0));
  scroll.mockRestore();
});

it("takes the worst of all the environments, not of the first hundred", async () => {
  const fine = Array.from({ length: 101 }, (_, i) => ({
    id: 100 + i,
    name: `Fine ${i}`,
    kind: "staging",
    problem: null,
  }));
  listed = [...fine, rows[2], rows[3]];
  open("/projects/1?view=workspace");
  const table = await screen.findByRole("grid", { name: "Environments" });
  const names = within(table).getAllByRole("rowheader");
  expect(names).toHaveLength(100);
  expect(within(names[0]).getByRole("link").textContent).toBe("Charlie");
}, 60_000); // a hundred rows and more take jsdom a while

const pane = () =>
  screen.getByRole("complementary", { name: "Workspace items" });
const paneLink = (label: string) =>
  within(pane()).getByRole("link", { name: new RegExp(label) });

it("keeps the open tab from one environment to the next, and Back returns", async () => {
  const { router, user } = open("/projects/1?view=workspace&child=1");
  await user.click(await screen.findByRole("tab", { name: "Logs" }));
  expect(await screen.findByText("log of Alpha")).toBeTruthy();
  await user.click(paneLink("Charlie"));
  expect(await screen.findByText("log of Charlie")).toBeTruthy();
  // Delta has no Logs: its first tab opens
  await user.click(paneLink("Delta"));
  expect(await screen.findByText("about Delta")).toBeTruthy();
  // and the next one that has it shows it again
  await user.click(paneLink("Alpha"));
  expect(await screen.findByText("log of Alpha")).toBeTruthy();
  router.history.back();
  expect(await screen.findByText("about Delta")).toBeTruthy();
  router.history.back();
  expect(await screen.findByText("log of Charlie")).toBeTruthy();
});

it("says under the name what is wrong, and leads to the rest", async () => {
  const { user } = open("/projects/1?view=workspace&child=3");
  const incident = await screen.findByRole("link", {
    name: "Odoo stopped answering",
  });
  expect(incident.getAttribute("href")).toBe("/incidents/9");
  // a warning, not one more link: the tone of what is wrong, an icon and the word for a reader
  const warning = incident.closest("[data-tone]")!;
  expect(warning.getAttribute("data-tone")).toBe("danger");
  expect(warning.textContent).toContain("Warning:");
  expect(warning.querySelector("svg")).toBeTruthy();
  await user.click(screen.getByRole("link", { name: "and 2 more" }));
  expect(await screen.findByText("three")).toBeTruthy();
  await user.click(paneLink("Alpha"));
  const line = await screen.findByText("Disk of its server: 96 % used");
  expect(line.closest("a")).toBeNull();
});

it("marks only what has a problem, in words", async () => {
  open("/projects/1?view=workspace");
  await screen.findByRole("grid", { name: "Environments" });
  const items = within(pane()).getAllByRole("link");
  expect(items.map((item) => item.textContent)).toEqual([
    "Charlie",
    "Bravo",
    "Alpha",
    "Delta",
  ]);
  const marks = within(pane()).getAllByRole("img");
  expect(marks.map((mark) => mark.getAttribute("aria-label"))).toEqual([
    "Open incident",
    "Out of date",
  ]);
  // one tip for the whole row, the same words for a screen reader
  expect(marks.map((mark) => mark.getAttribute("title"))).toEqual([null, null]);
  const row = within(pane()).getByRole("link", {
    name: "Charlie: Open incident",
  });
  await userEvent.setup().tab();
  row.focus();
  expect((await screen.findByRole("tooltip")).textContent).toBe(
    "Charlie: Open incident",
  );
});
