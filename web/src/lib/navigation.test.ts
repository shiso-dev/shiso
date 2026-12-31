import { expect, it, vi } from "vitest";
import {
  appOf,
  appsOf,
  breadcrumbTrail,
  forgetApp,
  lastApp,
  listBreadcrumbs,
  rememberApp,
  rewriteAddress,
} from "./navigation";

it("keeps the actual filtered list URL and truncates when returning to a crumb", () => {
  const list = { label: "Environments", href: "/environments?kind=production" };
  const record = { label: "Production", href: "/environments/12" };
  const trail = breadcrumbTrail([list], record);
  expect(trail).toEqual([list, record]);
  expect(breadcrumbTrail(trail, list)).toEqual([list]);
});
it("returns to the exact sorted cursor page even without a named filter", () => {
  const href = "/environments?ordering=-name&cursor=opaque&start=25";
  expect(
    listBreadcrumbs(undefined, "Environments", "/environments", href, ""),
  ).toEqual([{ label: "Environments", href }]);
});
it("retains related-list ancestry and removes obsolete filter crumbs", () => {
  const parent = { label: "Production", href: "/environments/12" };
  const list = { label: "Operations", href: "/operations?environment=12" };
  const previous = {
    label: "Running",
    href: "/operations?environment=12&filter=running",
  };
  const href =
    "/operations?environment=12&ordering=-state&cursor=next&start=25";
  expect(
    listBreadcrumbs(
      [parent, list, previous],
      "Operations",
      "/operations",
      href,
      "",
    ),
  ).toEqual([parent, { label: "Operations", href }]);
});

const menuItem = (route: string, child_routes?: string[]) => ({
  route,
  action: child_routes ? { child_routes } : {},
});
const fleet = {
  key: "fleet",
  items: [
    menuItem("/projects", ["/environments"]),
    menuItem("/clients"),
    menuItem("/operations"),
  ],
};
const monitoring = {
  key: "monitoring",
  items: [menuItem("/incidents"), menuItem("/operations")],
};
const apps = [fleet, monitoring];
const trailOf = (...hrefs: string[]) =>
  hrefs.map((href) => ({ label: href, href }));

it.each([
  ["a menu or a tile", ["/projects"], null, "fleet"],
  [
    "Fleet, environment, its incidents",
    ["/environments/1", "/incidents/5"],
    null,
    "fleet",
  ],
  ["a link in a new tab", ["/incidents/5"], "fleet", "monitoring"],
  ["search", ["/incidents/5?tab=a#b"], "fleet", "monitoring"],
  [
    "Attention, then an incident",
    ["/attention", "/incidents/5"],
    "fleet",
    "monitoring",
  ],
  [
    "a route in two apps, last used",
    ["/operations"],
    "monitoring",
    "monitoring",
  ],
  ["a route in two apps, no last", ["/operations"], null, "fleet"],
  ["a route in two apps, last not one", ["/operations"], "settings", "fleet"],
  ["no crumb in an app", ["/attention"], "monitoring", "monitoring"],
  ["no app and no last", ["/attention"], null, undefined],
  ["a last app the person lost", ["/preferences"], "gone", undefined],
  ["a path that only starts alike", ["/projects-old"], null, undefined],
  ["no trail", [], "fleet", "fleet"],
] as const)("app of a page: %s", (_name, hrefs, last, expected) => {
  expect(appOf(trailOf(...hrefs), apps, last)?.key).toBe(expected);
});

it("leaves out the groups that are not apps", () => {
  const groups = [{ key: "attention" }, { key: "fleet" }, { key: "account" }];
  expect(appsOf(groups)).toEqual([{ key: "fleet" }]);
});

it("ignores storage that throws", () => {
  const throwing = () => {
    throw new Error("blocked");
  };
  vi.stubGlobal("sessionStorage", {
    getItem: throwing,
    setItem: throwing,
    removeItem: throwing,
  });
  expect(() => rememberApp("fleet")).not.toThrow();
  expect(lastApp()).toBeNull();
  expect(() => forgetApp()).not.toThrow();
  vi.unstubAllGlobals();
});

const HERE = "/projects/1?view=workspace&child=2";
/** A router as `rewriteAddress` meets it: showing `HERE`, its `index`th entry, as the browser does. */
function routerAt({
  href = HERE,
  resolved = HERE,
  index = 2,
  browser = 2,
} = {}) {
  window.history.replaceState({ __TSR_index: browser }, "");
  return {
    history: {
      location: { href, state: { __TSR_index: index } },
      replace: vi.fn(),
    },
    state: { resolvedLocation: { href: resolved } },
    _scroll: { n: true },
  };
}

it("leaves the scroll to the top alone while the page is still arriving", () => {
  const router = routerAt({ resolved: "/projects/1?view=workspace" });
  rewriteAddress(router, HERE, {});
  expect(router.history.replace).toHaveBeenCalledWith(HERE, {});
  expect(router._scroll.n).toBe(true);
});
it("keeps the place of a page that has arrived and writes its trail again", () => {
  const router = routerAt();
  rewriteAddress(router, HERE, {});
  expect(router.history.replace).toHaveBeenCalledWith(HERE, {});
  expect(router._scroll.n).toBe(false);
});
it("writes nothing once the history names another address", () => {
  const router = routerAt({ href: "/projects/1?view=workspace" });
  rewriteAddress(router, HERE, {});
  expect(router.history.replace).not.toHaveBeenCalled();
  expect(router._scroll.n).toBe(true);
});
it("writes nothing while a Back waits for a save", () => {
  // the browser stands on the entry before, the router's history not yet
  const router = routerAt({ index: 2, browser: 1 });
  rewriteAddress(router, HERE, {});
  expect(router.history.replace).not.toHaveBeenCalled();
  expect(router._scroll.n).toBe(true);
});
it("writes with a stand-in router that has only history.replace", () => {
  const replace = vi.fn();
  rewriteAddress({ history: { replace } }, HERE, {});
  expect(replace).toHaveBeenCalledWith(HERE, {});
});
