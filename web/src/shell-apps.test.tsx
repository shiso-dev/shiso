import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { makeRouter } from "./router";
import { warmViews } from "./test-data";
import { appsData } from "./test-apps";

const metadata = {
  create: { allowed: false, reason: "No." },
  hash: "apps",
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
const mounted: ReturnType<typeof makeRouter>[] = [];
function mount(path: string, data = appsData()) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }));
  mounted.push(router);
  render(<App startData={data} router={router} />);
  return router;
}
const settle = async () => {
  for (const router of mounted.splice(0))
    await waitFor(() => {
      expect(router.state.isLoading).toBe(false);
      expect(router.state.status).toBe("idle");
    });
  cleanup();
};
const phone = (on: boolean) =>
  vi.spyOn(window, "matchMedia").mockImplementation(
    (media: string) =>
      ({
        media,
        matches: on && media === "(max-width: 45rem)",
        addEventListener() {},
        removeEventListener() {},
      }) as unknown as MediaQueryList,
  );

beforeAll(warmViews, 60_000);
beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const path = new URL(input.toString()).pathname;
      const value = path.includes("/views/")
        ? metadata
        : path.includes("/view-preferences/")
          ? { columns: ["name"] }
          : { count: 0, next: null, previous: null, results: [] };
      return new Response(JSON.stringify(value), {
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
});
afterEach(async () => {
  await settle();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const header = () => screen.getByRole("banner");
const appButton = (name: string) =>
  within(header()).getByRole("button", { name: `${name}: switch app` });
const menu = () => screen.getByRole("navigation", { name: "Main menu" });
const names = () =>
  [...menu().querySelectorAll("a, button")].map((e) => e.textContent);

it("shows only the current app's entries, a heading as a dropdown", async () => {
  mount("/discovery");
  await screen.findByRole("heading", { name: "Discovery" });
  expect(names()).toEqual(["Projects", "Clients", "Servers", "Operations"]);
  const heading = within(menu()).getByRole("button", { name: "Servers" });
  expect(heading.getAttribute("aria-current")).toBe("page");
  expect(appButton("Fleet")).toBeTruthy();
  // entries are text only
  expect(menu().querySelector("a svg")).toBeNull();
});

it("lists the apps under the current app's name, and opens one", async () => {
  const user = userEvent.setup();
  const router = mount("/projects");
  await screen.findByRole("heading", { name: "Projects" });
  await user.click(appButton("Fleet"));
  await screen.findByRole("menu", { name: "Fleet: switch app" });
  const entries = screen.getAllByRole("menuitem");
  expect(entries.map((e) => e.textContent)).toEqual([
    "Fleet",
    "Monitoring",
    "Settings",
  ]);
  expect(entries[0].getAttribute("aria-current")).toBe("page");
  await user.click(entries[1]);
  await waitFor(() =>
    expect(router.history.location.pathname).toBe("/incidents"),
  );
});

it("lights the entry of the page", async () => {
  mount("/clients");
  await screen.findByRole("heading", { name: "Clients" });
  expect(
    within(menu())
      .getByRole("link", { name: "Clients" })
      .getAttribute("aria-current"),
  ).toBe("page");
});

it("in Settings has the app name and no entries", async () => {
  mount("/roles");
  await screen.findByRole("tablist", { name: "Settings" });
  expect(names()).toEqual([]);
  expect(appButton("Settings").getAttribute("aria-current")).toBe("page");
});

it("draws Attention, search, theme and profile on the right, no Settings in the account menu", async () => {
  const user = userEvent.setup();
  mount("/preferences");
  const account = await screen.findByRole("button", { name: "Account menu" });
  expect(account.getAttribute("aria-current")).toBe("page");
  const order = [
    within(header()).getByRole("link", { name: /Attention/ }),
    within(header()).getByRole("button", { name: "Search" }),
    within(header()).getByRole("button", { name: "Theme" }),
    account,
  ];
  for (let i = 1; i < order.length; i++)
    expect(
      order[i - 1].compareDocumentPosition(order[i]) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  await user.click(account);
  await screen.findByRole("menu", { name: "Account menu" });
  expect(screen.getByRole("menuitem", { name: "Preferences" })).toBeTruthy();
  expect(screen.queryByRole("menuitem", { name: "Settings" })).toBeNull();
});

it("forgets the last app at sign-out", async () => {
  mount("/projects");
  await screen.findByRole("heading", { name: "Projects" });
  await waitFor(() =>
    expect(sessionStorage.getItem("shiso.app")).toBe("fleet"),
  );
  const form = document.querySelector("form[action='/accounts/logout/']")!;
  form.addEventListener("submit", (event) => event.preventDefault());
  (form as HTMLFormElement).requestSubmit();
  expect(sessionStorage.getItem("shiso.app")).toBeNull();
});

it("home has one tile per app, no app name, no entries, and remembers nothing", async () => {
  sessionStorage.setItem("shiso.app", "monitoring");
  mount("/home");
  const nav = await screen.findByRole("navigation", { name: "Apps" });
  expect(screen.getByRole("heading", { name: "Home menu" })).toBeTruthy();
  const tiles = within(nav).getAllByRole("link");
  expect(tiles.map((t) => t.textContent)).toEqual([
    "Fleet",
    "Monitoring",
    "Settings",
  ]);
  expect(tiles.map((t) => t.getAttribute("href"))).toEqual([
    "/projects",
    "/incidents",
    "/roles",
  ]);
  expect(tiles[1].querySelector(".lucide-package")).toBeTruthy();
  expect(names()).toEqual([]);
  expect(screen.queryByRole("button", { name: /switch app/ })).toBeNull();
  expect(
    screen.queryByRole("button", { name: "SHISO: Previous view" }),
  ).toBeNull();
  expect(sessionStorage.getItem("shiso.app")).toBe("monitoring");
});

it("with no app says so, and Attention still opens", async () => {
  mount("/home", appsData([]));
  expect(await screen.findByText("No apps")).toBeTruthy();
  expect(
    within(header()).getByRole("link", { name: /Attention/ }),
  ).toBeTruthy();
});

it.each(["button", "Escape"])(
  "goes back to the previous view with the same address by %s",
  async (how) => {
    const user = userEvent.setup();
    const router = mount("/projects?view=list");
    await screen.findByRole("heading", { name: "Projects" });
    await user.click(screen.getByRole("link", { name: "SHISO: All apps" }));
    await screen.findByRole("navigation", { name: "Apps" });
    if (how === "button")
      await user.click(
        screen.getByRole("button", { name: "SHISO: Previous view" }),
      );
    else await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(router.history.location.pathname).toBe("/projects"),
    );
    expect(router.history.location.search).toBe("?view=list");
  },
);

it("sends typing on home to the one search box, and leaves ? to the shortcut list", async () => {
  const user = userEvent.setup();
  mount("/home");
  await screen.findByRole("navigation", { name: "Apps" });
  expect(screen.queryByRole("combobox")).toBeNull();
  await user.keyboard("ro");
  const box = screen.getByRole("combobox");
  expect(document.activeElement).toBe(box);
  expect((box as HTMLInputElement).value).toBe("ro");
  expect(await screen.findByRole("option", { name: /Roles/ })).toBeTruthy();
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(
    within(header()).getByRole("button", { name: "Search" }),
  );
  expect(screen.queryByRole("combobox")).toBeNull();
  await user.keyboard("?");
  expect(await screen.findByRole("dialog")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
  // the sheet's open state outlives the app, so it is closed for the next test
  await user.keyboard("{Escape}");
});

it("moves between tiles with the arrow keys, Home and End", async () => {
  const user = userEvent.setup();
  mount("/home");
  const nav = await screen.findByRole("navigation", { name: "Apps" });
  const [first, second, third] = within(nav).getAllByRole("link");
  first.focus();
  await user.keyboard("{ArrowRight}");
  expect(document.activeElement).toBe(second);
  await user.keyboard("{End}");
  expect(document.activeElement).toBe(third);
  await user.keyboard("{ArrowLeft}");
  expect(document.activeElement).toBe(second);
  await user.keyboard("{Home}");
  expect(document.activeElement).toBe(first);
});

it("on a phone the app's name lists its entries, then the other apps", async () => {
  phone(true);
  const user = userEvent.setup();
  const router = mount("/discovery");
  await screen.findByRole("heading", { name: "Discovery" });
  expect(screen.queryByRole("button", { name: "More areas" })).toBeNull();
  const switcher = appButton("Fleet");
  // its menu holds the page, so it says so
  expect(switcher.getAttribute("aria-current")).toBe("page");
  await user.click(switcher);
  await screen.findByRole("menu", { name: "Fleet: switch app" });
  expect(screen.getAllByRole("menuitem").map((e) => e.textContent)).toEqual([
    "Projects",
    "Clients",
    "Servers",
    "Discovery",
    "Operations",
    "Monitoring",
    "Settings",
  ]);
  expect(screen.getByRole("group", { name: "Servers" })).toBeTruthy();
  await user.click(screen.getByRole("menuitem", { name: "Monitoring" }));
  await waitFor(() =>
    expect(router.history.location.pathname).toBe("/incidents"),
  );
});

it("on a phone with no current app the logo goes to all apps", async () => {
  phone(true);
  mount("/attention");
  const link = await screen.findByRole("link", { name: "SHISO: All apps" });
  expect(link.getAttribute("href")).toBe("/home");
});

it("closes an open menu with Escape first, then goes back", async () => {
  const user = userEvent.setup();
  const router = mount("/projects");
  await screen.findByRole("heading", { name: "Projects" });
  await user.click(screen.getByRole("link", { name: "SHISO: All apps" }));
  await screen.findByRole("navigation", { name: "Apps" });
  await user.click(screen.getByRole("button", { name: "Account menu" }));
  await screen.findByRole("menu", { name: "Account menu" });
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  expect(router.history.location.pathname).toBe("/home");
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(router.history.location.pathname).toBe("/projects"),
  );
});
