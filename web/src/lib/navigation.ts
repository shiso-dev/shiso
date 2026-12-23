export interface Crumb {
  label: string;
  href: string;
}
/** The menu group whose items are the Settings tabs (`base.menu_settings` in the XML files). */
export const SETTINGS_GROUP = "base.menu_settings";
export type NavigationKind = "menu" | "breadcrumb" | "drill-in" | "context";
import type { RecordTrail } from "./view-types";
declare module "@tanstack/history" {
  interface HistoryState {
    breadcrumbs?: Crumb[];
    navigationKind?: NavigationKind;
    pointer?: boolean;
    recordTrail?: RecordTrail;
    /** Display names for fields preset in the address of a new record. */
    prefill?: Record<string, unknown>;
  }
}

/** A menu item whose page is a list: a model's window, or Attention (a client action that lists). */
export const showsList = (item: {
  action: { type: string; tag?: string };
}): boolean => item.action.type === "window" || item.action.tag === "attention";

/** Pages that are in no menu keep a way back (the walk forbids a dead end). */
export const OUTSIDE_THE_MENUS: Record<string, Crumb[]> = {
  "/design/components": [
    { label: "Settings", href: "/settings" },
    { label: "Components", href: "/design/components" },
  ],
};

export function breadcrumbTrail(trail: Crumb[], target: Crumb): Crumb[] {
  const existing = trail.findIndex((crumb) => crumb.href === target.href);
  return existing < 0 ? [...trail, target] : trail.slice(0, existing + 1);
}

export function listBreadcrumbs(
  trail: Crumb[] | undefined,
  label: string,
  route: string,
  href: string,
  filterLabel: string,
): Crumb[] {
  let base = trail ?? [{ label, href: route }];
  for (let index = base.length - 1; index >= 0; index--) {
    if (
      base[index].label === label &&
      base[index].href.split("?")[0] === route
    ) {
      base = base.slice(0, index + 1);
      break;
    }
  }
  return filterLabel
    ? [...base, { label: filterLabel, href }]
    : [...base.slice(0, -1), { label, href }];
}

let lastAction = "";
/** Remembers how the page now showing was reached (history action). Call once per router. */
export function trackArrival(history: {
  subscribe: (cb: (event: { action: { type: string } }) => void) => unknown;
}) {
  history.subscribe(({ action }) => (lastAction = action.type));
}
/** Back, Forward and a breadcrumb put the person where they were: focus belongs in the page's
 * search box (as in Odoo), not on the control they used. */
export function arrivedByReturn(kind: NavigationKind | undefined) {
  return (
    kind === "breadcrumb" || ["POP", "BACK", "FORWARD"].includes(lastAction)
  );
}
