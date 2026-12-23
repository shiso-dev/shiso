// Decision 0175 keeps the shown screen while the next one loads. The trail and the address must
// still follow what the user did: a workspace drawn with its data at once names its record in the
// breadcrumb, a sort made while a filter still loads keeps the filter, and the busy page is inside
// the main landmark.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "./App";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import type { ViewMetadata } from "./lib/view-types";

const field = {
  type: "field",
  key: "name",
  field: "name",
  label: "Name",
  ordering: "name",
};
const config = {
  model: "tenancy.Environment",
  route: "/environments",
  endpoint: "/api/v1/models/tenancy.environment/",
  label: "Environments",
};
const workspace = {
  model: "tenancy.Environment",
  parent_filter: "parent",
  group_by: "name",
  title: "name",
  problem: "name",
  rank: "",
  groups: [],
  show_empty_groups: false,
  group_icons: {},
  item_icon: "",
  create_in_group: false,
  landing: "",
  scan_group: "",
  more_group: "",
  more_action: "",
  more_label: "",
  more_after: 0,
  resource: config,
};
const metadata = {
  create: { allowed: false, reason: "No." },
  hash: "loading-trail",
  actions: [],
  filters: {
    type: "filters",
    key: "filters",
    label: "Filters",
    children: [{ type: "filter", key: "staging", label: "Staging" }],
  },
  list: { type: "list", key: "list", label: "Environments", children: [field] },
  form: {
    type: "form",
    key: "form",
    label: "Environment",
    title: "name",
    children: [],
  },
  workspace,
} as unknown as ViewMetadata;
const rows = [1, 2].map((id) => ({
  id,
  name: `Environment ${id}`,
  actions: {},
}));

const found = {
  ...metadata,
  hash: "loading-trail-children",
  workspace: {
    ...workspace,
    resource: {
      model: "discovery.Resource",
      route: "/resources",
      endpoint: "/api/v1/models/discovery.resource/",
      label: "Found items",
    },
  },
} as unknown as ViewMetadata;

let held: Promise<void> | null = null;
let views = metadata;
let children = rows;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  held = null;
  views = metadata;
  children = rows;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (url.searchParams.has("filter") || url.pathname.endsWith("/2"))
        await held;
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      const value = url.pathname.includes("/views/")
        ? views
        : /environment\/\d+$/.test(url.pathname)
          ? rows[0]
          : {
              count: 2,
              next: null,
              previous: null,
              results: url.searchParams.has("parent") ? children : rows,
            };
      return new Response(JSON.stringify(value), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const realSetTimeout = globalThis.setTimeout;
const tick = async (ms: number) => {
  await act(() => vi.advanceTimersByTimeAsync(ms));
  await act(() => new Promise<void>((done) => realSetTimeout(done, 15)));
};
const listShown = () =>
  Boolean(screen.queryByRole("heading", { name: "Environments" }));

async function openList(address: string) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [address] }));
  render(<App startData={startData} router={router} />);
  for (let i = 0; i < 200 && !screen.queryByText("Environment 2"); i++)
    await tick(50);
  expect(listShown()).toBe(true);
  return router;
}

it("names the opened workspace's record in the breadcrumb, not 'Details'", async () => {
  const router = await openList("/environments");
  void router.navigate({
    to: "/environments/$id",
    params: { id: "1" },
    search: { view: "workspace" },
  });
  for (let i = 0; i < 200 && listShown(); i++) await tick(50);
  await tick(200);
  const trail = screen.getAllByRole("navigation", { name: "Breadcrumb" });
  const text = trail.map((nav) => nav.textContent).join(" ");
  expect(text).toContain("Environment 1");
  expect(text).not.toContain("Details");
  expect(
    trail.some((nav) =>
      within(nav).queryByRole("link", { name: "Environments" }),
    ),
  ).toBe(true);
});

it("keeps a filter that still loads when the list is sorted", async () => {
  const router = await openList("/environments");
  let open!: () => void;
  held = new Promise<void>((resolve) => (open = resolve));
  void router.navigate({ to: "/environments", search: { filter: "staging" } });
  await tick(100);
  // The filtered list is still loading, so the unfiltered list is the screen: sort it.
  fireEvent.click(screen.getByRole("columnheader", { name: /^Name/ }));
  open();
  for (let i = 0; i < 100 && !router.state.location.search.ordering; i++)
    await tick(50);
  expect(router.state.location.search).toMatchObject({
    filter: "staging",
    ordering: "name",
  });
});

it("marks the page inside the main landmark busy while the next one loads", async () => {
  const router = await openList("/environments");
  let open!: () => void;
  held = new Promise<void>((resolve) => (open = resolve));
  void router.navigate({ to: "/environments", search: { filter: "staging" } });
  await tick(100);
  expect(document.querySelector("main [aria-busy='true']")).not.toBeNull();
  open();
  for (let i = 0; i < 100 && document.querySelector("[aria-busy='true']"); i++)
    await tick(50);
  expect(document.querySelector("[aria-busy='true']")).toBeNull();
});

it("keeps the list until the workspace's chosen item is in too", async () => {
  const router = await openList("/environments");
  let open!: () => void;
  held = new Promise<void>((resolve) => (open = resolve));
  void router.navigate({
    to: "/environments/$id",
    params: { id: "1" },
    search: { view: "workspace", child: "2" },
  });
  await tick(1000);
  // The chosen item's record is still loading: the list stays, not a frame with an empty body.
  expect(listShown()).toBe(true);
  open();
  for (let i = 0; i < 200 && listShown(); i++) await tick(50);
  expect(listShown()).toBe(false);
});

const breadcrumb = () =>
  screen
    .getAllByRole("navigation", { name: "Breadcrumb" })
    .map((nav) => nav.textContent)
    .join(" ");
async function openChild() {
  views = found;
  children = rows.map((row) => ({ ...row, name: `Database ${row.id}` }));
  const router = makeRouter(
    createMemoryHistory({
      initialEntries: ["/environments/1?view=workspace&child=2"],
    }),
  );
  render(<App startData={startData} router={router} />);
  for (
    let i = 0;
    i < 200 && !document.body.textContent?.includes("Database 2");
    i++
  )
    await tick(50);
  await tick(200);
  expect(breadcrumb()).toContain("Database 2");
  return router;
}

it("names the chosen item again when its workspace is opened from a menu while it shows", async () => {
  const router = await openChild();
  void router.navigate({
    to: "/environments/$id",
    params: { id: "1" },
    search: { view: "workspace", child: "2" },
    state: { navigationKind: "menu", pointer: false },
  });
  await tick(300);
  expect(breadcrumb()).toContain("Database 2");
  expect(breadcrumb()).not.toContain("Details");
});

it("follows a new name of the chosen item when the workspace reads its items again", async () => {
  await openChild();
  children = children.map((row) => ({ ...row, name: `Renamed ${row.id}` }));
  const later = Date.now() + 60 * 60 * 1000;
  const now = vi.spyOn(Date, "now").mockReturnValue(later);
  focusManager.setFocused(false);
  focusManager.setFocused(true);
  await tick(300);
  now.mockRestore();
  focusManager.setFocused(undefined);
  expect(document.body.textContent).toContain("Renamed 1");
  expect(breadcrumb()).toContain("Renamed 2");
});
