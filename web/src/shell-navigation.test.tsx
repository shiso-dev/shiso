import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { startData } from "./test-data";
import { makeRouter } from "./router";

const metadata = {
  create: { allowed: false, reason: "No." },
  hash: "navigation",
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "List",
    children: [{ type: "field", key: "name", field: "name", label: "Name" }],
  },
  form: { type: "form", key: "form", label: "Form", children: [] },
};
// The pages load their data before the router moves to them (decision 0175), so the API answers.
// A test must not end while its router still loads: React would hear of the result after the
// test environment is gone ("window is not defined").
const mounted: ReturnType<typeof makeRouter>[] = [];
function mount(
  history: ReturnType<typeof createMemoryHistory>,
  data: Parameters<typeof App>[0]["startData"] = startData,
) {
  const router = makeRouter(history);
  mounted.push(router);
  render(<App startData={data} router={router} />);
  return router;
}
async function settleAndUnmount() {
  for (const router of mounted.splice(0))
    await waitFor(() => {
      expect(router.state.isLoading).toBe(false);
      expect(router.state.status).toBe("idle");
    });
  cleanup();
}
afterEach(async () => {
  await settleAndUnmount();
  vi.unstubAllGlobals();
});
const answerApi = vi.fn(async (input: URL) => {
  const path = new URL(input.toString()).pathname;
  const value = path.includes("/views/")
    ? metadata
    : path.includes("/view-preferences/")
      ? { columns: ["name"] }
      : { count: 0, next: null, previous: null, results: [] };
  return new Response(JSON.stringify(value), {
    headers: { "Content-Type": "application/json" },
  });
});

it("navigates with menu links, keeps history and focuses search with Ctrl K", async () => {
  const history = createMemoryHistory({
    initialEntries: ["/environments?kind=production"],
  });
  vi.stubGlobal("fetch", answerApi);
  const user = userEvent.setup();
  mount(history);
  await screen.findByRole(
    "heading",
    { name: "Environments" },
    { timeout: 5000 },
  );
  const link = screen.getByRole("link", { name: "Clients" });
  await user.click(link);
  await screen.findByRole("heading", { name: "Clients" });
  expect(history.location.pathname).toBe("/clients");
  expect(history.location.state.navigationKind).toBe("menu");
  history.back();
  await screen.findByRole("heading", { name: "Environments" });
  expect(history.location.search).toBe("?kind=production");
  await user.keyboard("{Control>}k{/Control}");
  expect(document.activeElement).toBe(
    screen.getByLabelText("Search projects, servers and everything else"),
  );
  await waitFor(() =>
    expect(
      screen
        .getByRole("link", { name: "Environments" })
        .getAttribute("aria-current"),
    ).toBe("page"),
  );
});
it("draws supplied wording and gives unknown URLs a useful page", async () => {
  const user = {
    ...startData,
    authority: { is_administrator: false },
    navigation: {
      hash: "supplied-tree",
      version: 2,
      apps: [
        {
          key: "inventory",
          label: "Workspace",
          items: [
            {
              key: "environments",
              label: "Sites",
              route: "/environments",
              action: {
                type: "window" as const,
                model: "tenancy.Environment",
                views: ["list", "form"],
                parameters: {},
              },
            },
          ],
        },
      ],
    },
  };
  vi.stubGlobal("fetch", answerApi);
  const router = mount(
    createMemoryHistory({ initialEntries: ["/environments"] }),
    user,
  );
  await screen.findByRole("heading", { name: "Sites" });
  expect(screen.queryByRole("link", { name: "Clients" })).toBeNull();
  expect(screen.queryByRole("link", { name: "Hosts" })).toBeNull();
  const unknown = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(new Response("{}", { status: 404 }));
  try {
    await router.navigate({ to: "/no-such-page" });
    expect(
      await screen.findByRole("heading", { name: "Page not found" }),
    ).toBeTruthy();
  } finally {
    unknown.mockRestore();
  }
});

function windowItem(key: string, label: string, model: string) {
  return {
    key,
    label,
    route: `/${key}`,
    action: {
      type: "window" as const,
      model,
      views: ["list", "form"],
      parameters: {},
    },
  };
}
it("shows an app with several entries as a dropdown lit on each of its pages", async () => {
  const servers = [
    windowItem("hosts", "Servers", "agents.Host"),
    windowItem("discovery", "Discovery", "discovery.Candidate"),
  ];
  const tree = (items: typeof servers) => ({
    ...startData,
    navigation: {
      hash: "fleet.menu_servers",
      version: 2,
      apps: [{ key: "fleet.menu_servers", label: "Servers", items }],
    },
  });
  const user = userEvent.setup();
  mount(createMemoryHistory({ initialEntries: ["/discovery"] }), tree(servers));
  await screen.findByRole("heading", { name: "Discovery" });
  const trigger = screen.getByRole("button", { name: "Servers" });
  expect(trigger.getAttribute("aria-current")).toBe("page");
  await user.click(trigger);
  const entries = await screen.findAllByRole("menuitem");
  expect(entries.map((entry) => entry.textContent)).toEqual([
    "Servers",
    "Discovery",
  ]);
  expect(entries[1].getAttribute("aria-current")).toBe("page");
  await settleAndUnmount();
  // A person who cannot see Discovery has the one entry, as a plain link.
  mount(
    createMemoryHistory({ initialEntries: ["/hosts"] }),
    tree(servers.slice(0, 1)),
  );
  const link = await screen.findByRole("link", { name: "Servers" });
  expect(screen.queryByRole("button", { name: "Servers" })).toBeNull();
  expect(link.getAttribute("aria-current")).toBe("page");
});

it("draws the icon the menu sends, and none for a menu without one", async () => {
  const tree = {
    ...startData,
    navigation: {
      hash: "icons",
      version: 2,
      apps: [
        {
          key: "a",
          label: "Alpha",
          icon: "server",
          items: [
            windowItem("hosts", "One", "agents.Host"),
            windowItem("discovery", "Two", "discovery.Candidate"),
          ],
        },
        {
          key: "b",
          label: "Beta",
          items: [{ ...windowItem("beta", "Beta", "m.B"), icon: "bell" }],
        },
        {
          key: "c",
          label: "Gamma",
          items: [windowItem("gamma", "Gamma", "m.C")],
        },
      ],
    },
  };
  mount(createMemoryHistory({ initialEntries: ["/discovery"] }), tree);
  await screen.findByRole("heading", { name: "Two" });
  const glyph = (name: string) =>
    screen
      .getByRole(name === "Alpha" ? "button" : "link", { name })
      .querySelector("svg.lucide");
  expect(glyph("Alpha")?.classList.contains("lucide-server")).toBe(true);
  expect(glyph("Beta")?.classList.contains("lucide-bell")).toBe(true);
  expect(glyph("Gamma")).toBeNull();
});
