import { beforeAll, afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import axe from "axe-core";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { ViewMetadata } from "../../lib/view-types";

const metadata: ViewMetadata = {
  hash: "grouping",
  create: { allowed: false },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Environments",
    group_by: [{ key: "kind", label: "Type" }],
    children: [
      {
        type: "field",
        key: "name",
        field: "name",
        label: "Environment",
        ordering: "name",
      },
    ],
  },
  form: {
    type: "form",
    key: "form",
    title: "name",
    label: "Environment",
    children: [{ type: "field", key: "name", field: "name", label: "Name" }],
  },
};
const requests: URL[] = [];
beforeAll(warmViews, 60_000);
beforeEach(() => {
  requests.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input);
      requests.push(url);
      const value = url.pathname.includes("/view-preferences/")
        ? { columns: ["name"] }
        : url.pathname.includes("/views/")
          ? metadata
          : url.pathname.endsWith("/1")
            ? { id: 1, name: "Staging row" }
            : url.searchParams.has("group_by")
              ? {
                  count: 28,
                  has_more: false,
                  groups: [{ value: "staging", label: "Staging", count: 28 }],
                }
              : {
                  count: 28,
                  next: url.searchParams.has("cursor")
                    ? null
                    : "/api/v1/models/tenancy.environment/?kind=staging&cursor=next",
                  previous: url.searchParams.has("cursor")
                    ? "/api/v1/models/tenancy.environment/?kind=staging"
                    : null,
                  results: [{ id: 1, name: "Staging row" }],
                };
      return new Response(JSON.stringify(value));
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());
it("expands a calendar group through its range conditions, preserving existing conditions", async () => {
  const range = [
    "&",
    ["created_at", ">=", "2026-11-01T00:00:00-04:00"],
    ["created_at", "<", "2026-12-01T00:00:00-05:00"],
  ];
  const prior = [["action_version", "=", 1]];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input);
      requests.push(url);
      return new Response(
        JSON.stringify(
          url.pathname.includes("/views/")
            ? metadata
            : url.pathname.includes("/view-preferences/")
              ? { columns: ["name"] }
              : url.searchParams.has("group_by")
                ? {
                    count: 1,
                    has_more: false,
                    groups: [
                      {
                        value: "2026-11-01T00:00:00-04:00",
                        label: "November 2026",
                        count: 1,
                        domain: range,
                      },
                    ],
                  }
                : {
                    count: 1,
                    results: [{ id: 1, name: "Staging row" }],
                    next: null,
                    previous: null,
                  },
        ),
      );
    }),
  );
  const { user } = mount(
    `/environments?group_by=created_at:month&domain=${encodeURIComponent(JSON.stringify(prior))}`,
  );
  await user.click(
    await screen.findByRole(
      "button",
      { name: "November 2026 (1)" },
      { timeout: 5000 },
    ),
  );
  await screen.findByRole("link", { name: "Staging row" });
  const query = requests.find(
    (url) =>
      url.pathname.endsWith("/tenancy.environment/") &&
      !url.searchParams.has("group_by"),
  )!;
  expect(JSON.parse(query.searchParams.get("domain")!)).toEqual([
    "&",
    ...prior,
    ...range,
  ]);
  expect(query.searchParams.has("created_at")).toBe(false);
  expect(query.searchParams.has("created_at:month")).toBe(false);
  expect(
    requests
      .find((url) => url.searchParams.has("group_by"))
      ?.searchParams.get("timezone"),
  ).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
});
function mount(path = "/environments") {
  const history = createMemoryHistory({ initialEntries: [path] });
  const router = makeRouter(history);
  return {
    ...render(<App startData={startData} router={router} />),
    history,
    user: userEvent.setup(),
  };
}
it("opens the lazy group menu by keyboard with focus return and no axe violations", async () => {
  const { user } = mount();
  const trigger = await screen.findByRole(
    "button",
    { name: "Search options" },
    { timeout: 5000 },
  );
  trigger.focus();
  await user.keyboard("{Enter}");
  await screen.findByRole("button", { name: "Type" }, { timeout: 5000 });
  expect((await axe.run(document.body)).violations).toEqual([]);
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(document.activeElement).toBe(
      screen.getByLabelText("Search this list"),
    ),
  );
  trigger.focus();
  await user.keyboard("{Enter}");
  const option = await screen.findByRole(
    "button",
    { name: "Type" },
    { timeout: 5000 },
  );
  option.focus();
  await user.keyboard("{Enter}{Escape}");
  await screen.findByRole("button", { name: "Staging (28)" });
  expect(
    requests.some((url) => url.searchParams.get("group_by") === "kind"),
  ).toBe(true);
});
it("loads ordinary scoped rows only on expansion and retains URL state, paging and breadcrumb", async () => {
  const { user, history } = mount(
    "/environments?group_by=kind&search=Staging&ordering=name",
  );
  const group = await screen.findByRole("button", { name: "Staging (28)" });
  expect(screen.queryByRole("link", { name: "Staging row" })).toBeNull();
  expect(
    requests.filter(
      (url) =>
        url.pathname.endsWith("/tenancy.environment/") &&
        !url.searchParams.has("group_by"),
    ),
  ).toHaveLength(0);
  group.focus();
  await user.keyboard("{Enter}");
  await screen.findByRole("link", { name: "Staging row" });
  expect(new URLSearchParams(history.location.search).get("expanded")).toBe(
    '["staging"]',
  );
  expect((await axe.run(document.body)).violations).toEqual([]);
  const rowQuery = requests.find(
    (url) => url.searchParams.get("kind") === "staging",
  )!;
  expect(rowQuery.searchParams.get("search")).toBe("Staging");
  expect(rowQuery.searchParams.get("ordering")).toBe("name");
  await user.click(screen.getByRole("button", { name: "Next page" }));
  await waitFor(() =>
    expect(history.location.search).toContain("group_cursor.staging=next"),
  );
  await screen.findByText("26–26 of 28");
  await user.click(screen.getByRole("link", { name: "Staging row" }));
  await screen.findByRole("heading", { name: "Staging row" });
  expect(screen.getByText("26 / 28")).toBeTruthy();
  await user.click(screen.getByRole("link", { name: "Search: Staging" }));
  await screen.findByRole("button", { name: "Staging (28)", expanded: true });
  expect(history.location.search).toContain("group_cursor.staging=next");
});
it("restores expanded groups from the address and clears their cursors on sorting", async () => {
  const { user, history } = mount(
    "/environments?group_by=kind&expanded=staging&group_cursor.staging=next&group_start.staging=25",
  );
  await screen.findByRole("link", { name: "Staging row" });
  await user.click(screen.getByRole("columnheader", { name: "Environment" }));
  await waitFor(() =>
    expect(history.location.search).toContain("ordering=name"),
  );
  expect(history.location.search).not.toContain("group_cursor");
  expect(history.location.search).not.toContain("group_start");
});

it("clears the former groups' cursors when grouping changes", async () => {
  const { user, history } = mount(
    "/environments?group_by=kind&expanded=staging&group_cursor.staging=next&group_start.staging=25",
  );
  await screen.findByRole("link", { name: "Staging row" });
  await user.click(screen.getByRole("button", { name: "Remove Type" }));
  await waitFor(() =>
    expect(history.location.search).not.toContain("group_by"),
  );
  expect(history.location.search).not.toContain("group_cursor");
  expect(history.location.search).not.toContain("group_start");
});
it("folds the title into one row on a list and keeps the trail on a record", async () => {
  const { unmount } = mount("/environments");
  await screen.findByRole("heading", { level: 1, name: "Environments" });
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  const frame = document.querySelector<HTMLElement>("[data-page-frame]")!;
  expect(within(frame).getAllByText("Environments")).toHaveLength(1);
  expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
  expect(frame.querySelector("h1")).not.toBeNull();
  await waitFor(() =>
    expect(frame.querySelector("#record-actions button")).not.toBeNull(),
  );
  unmount();
  mount("/environments/1");
  const trail = await screen.findByRole(
    "navigation",
    { name: "Breadcrumb" },
    { timeout: 5000 },
  );
  expect(
    trail.querySelectorAll("li, [aria-current=page]").length,
  ).toBeGreaterThanOrEqual(2);
});
it("closes the list search panel when a pointer lands outside, not inside its box", async () => {
  const { user } = mount();
  const input = await screen.findByLabelText("Search this list");
  await user.click(input);
  await screen.findByRole("dialog", { name: "Search options" });
  await user.click(input);
  expect(screen.getByRole("dialog", { name: "Search options" })).toBeTruthy();
  await user.pointer({ keys: "[MouseLeft]", target: document.body });
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Search options" })).toBeNull(),
  );
});
it("closes the list search panel when focus moves to an element outside", async () => {
  const { user } = mount();
  await user.click(await screen.findByLabelText("Search this list"));
  await screen.findByRole("dialog", { name: "Search options" });
  screen.getByRole("button", { name: "Search" }).focus();
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Search options" })).toBeNull(),
  );
});
it("closes the header search results when a pointer lands outside, not inside its box", async () => {
  const { user } = mount();
  await user.click(await screen.findByRole("button", { name: "Search" }));
  const input = screen.getByLabelText(
    "Search projects, servers and everything else",
  );
  await screen.findByText("Commands");
  await user.click(input);
  expect(screen.getByText("Commands")).toBeTruthy();
  await user.pointer({ keys: "[MouseLeft]", target: document.body });
  await waitFor(() => expect(screen.queryByText("Commands")).toBeNull());
});
