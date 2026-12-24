import { expect, it, vi } from "vitest";
import {
  appOf,
  appsOf,
  breadcrumbTrail,
  forgetApp,
  lastApp,
  listBreadcrumbs,
  rememberApp,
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
