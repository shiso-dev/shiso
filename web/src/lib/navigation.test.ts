import { expect, it } from "vitest";
import { breadcrumbTrail, listBreadcrumbs } from "./navigation";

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
