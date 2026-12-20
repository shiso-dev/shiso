// Decision 0175 point 2: opening a record in its workspace keeps the previous screen until the
// workspace's own reads (its children) are in; no blank frame between the two pages.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "./App";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import type { ViewMetadata } from "./lib/view-types";

const field = { type: "field", key: "name", field: "name", label: "Name" };
const config = {
  model: "tenancy.Environment",
  route: "/environments",
  endpoint: "/api/v1/models/tenancy.environment/",
  label: "Environments",
};
const metadata = {
  create: { allowed: false, reason: "No." },
  hash: "workspace-loading",
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: { type: "list", key: "list", label: "Environments", children: [field] },
  form: {
    type: "form",
    key: "form",
    label: "Environment",
    title: "name",
    children: [],
  },
  workspace: {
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
    scan_action: "",
    scan_label: "",
    more_group: "",
    more_action: "",
    more_label: "",
    more_after: 0,
    resource: config,
  },
} as unknown as ViewMetadata;
const rows = [1, 2].map((id) => ({
  id,
  name: `Environment ${id}`,
  actions: {},
}));

let held: Promise<void> | null = null;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  held = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (url.searchParams.has("parent")) await held;
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      const value = url.pathname.includes("/views/")
        ? metadata
        : /environment\/\d+$/.test(url.pathname)
          ? rows[0]
          : { count: 2, next: null, previous: null, results: rows };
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

it("keeps the list on screen until the workspace's children are in", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/environments"] }),
  );
  render(<App startData={startData} router={router} />);
  for (let i = 0; i < 200 && !screen.queryByText("Environment 2"); i++)
    await tick(50);
  expect(listShown()).toBe(true);

  let open!: () => void;
  held = new Promise<void>((resolve) => (open = resolve));
  void router.navigate({
    to: "/environments/$id",
    params: { id: "1" },
    search: { view: "workspace" },
  });
  await tick(1000);
  // The children are still loading: the list is still the screen, not a blank frame.
  expect(listShown()).toBe(true);

  open();
  for (let i = 0; i < 200 && listShown(); i++) await tick(50);
  expect(listShown()).toBe(false);
  expect(screen.getAllByText("Environment 1").length).toBeGreaterThan(0);
});
