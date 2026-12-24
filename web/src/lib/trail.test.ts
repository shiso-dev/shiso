import { expect, it } from "vitest";
import {
  addressOf,
  breadcrumbTrail,
  listTrail,
  pagedCrumbs,
} from "./navigation";
import type { Crumb } from "./navigation";
import type { RecordTrail } from "./view-types";

const projects = { label: "Projects", href: "/projects" };
const project = { label: "Acme", href: "/projects/1?view=workspace" };
const environment = {
  label: "Production",
  href: "/projects/1?view=workspace&child=5",
};

it("goes back to a record that is already in the trail, however its address is written", () => {
  const trail = [projects, project, environment];
  expect(
    breadcrumbTrail(trail, { label: "Acme", href: "/projects/1" }),
  ).toEqual([projects, project]);
});

it("tells one workspace child from another, and one filtered list from another", () => {
  const staging = {
    label: "Staging",
    href: "/projects/1?view=workspace&child=6",
  };
  expect(breadcrumbTrail([project, environment], staging)).toEqual([
    project,
    environment,
    staging,
  ]);
  const filtered = { label: "Staging", href: "/environments?filter=staging" };
  const all = { label: "Environments", href: "/environments" };
  expect(breadcrumbTrail([all], filtered)).toEqual([all, filtered]);
});

it("keeps the trail small however many records are opened, and the pager keeps earlier pagers", () => {
  let live: Crumb[] = [{ label: "List 0", href: "/list-0" }];
  const sizes: number[] = [];
  for (let step = 0; step < 20; step++) {
    // A list is a step of the trail; its row opens the record with the list's own trail.
    live = breadcrumbTrail(live, {
      label: `List ${step}`,
      href: `/list-${step}`,
    });
    const recordTrail = listTrail({ crumbs: live } as RecordTrail);
    live = [
      ...live,
      { label: `Record ${step}`, href: `/record-${step}/1`, recordTrail },
    ];
    sizes.push(JSON.stringify(live).length);
  }
  const growth = sizes.slice(1).map((size, index) => size - sizes[index]);
  expect(growth[18]).toBeLessThan(growth[9] * 3);
  expect(sizes[19]).toBeLessThan(40_000);

  const last = live.at(-1)!;
  const next = pagedCrumbs(last.recordTrail!.crumbs!, live.slice(0, -1));
  expect(next.map((crumb) => crumb.href)).toEqual(
    live.slice(0, -1).map((crumb) => crumb.href),
  );
  expect(next[1].recordTrail).toBeDefined();
});

it("reads the tab in an address apart from the record it names", () => {
  const tabbed = { ...environment, href: `${environment.href}#tab=operations` };
  const trail = [projects, project, tabbed];
  expect(breadcrumbTrail(trail, environment)).toEqual(trail);
  const address = addressOf(tabbed.href);
  expect([address.to, address.search(), address.hash]).toEqual([
    "/projects/1",
    { view: "workspace", child: "5" },
    "tab=operations",
  ]);
});
