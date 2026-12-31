import { registry } from "./registry";
export interface Crumb {
  label: string;
  href: string;
  /** The list and place this record was opened with, so going back to it brings its pager. */
  recordTrail?: RecordTrail;
}
/** The menu group whose items are the Settings tabs (`base.menu_settings` in the XML files). */
export const SETTINGS_GROUP = "base.menu_settings";
export type NavigationKind = "menu" | "breadcrumb" | "drill-in" | "context";
import type { RecordTrail } from "./view-types";
declare module "@tanstack/history" {
  interface HistoryState {
    breadcrumbs?: Crumb[];
    /** The page wrote its own trail into the history: no arrival, so nothing is loaded again. */
    trailWrite?: boolean;
    navigationKind?: NavigationKind;
    pointer?: boolean;
    /** The home menu was reached from a page, so "Previous view" goes back to it. */
    previous?: boolean;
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

/** One record has one step, with or without `?view`; a list's query tells its steps apart. */
function placeOf(href: string): string {
  const [path, query = ""] = href.split("#")[0].split("?");
  return /^\/[\w-]+\/\d+$/.test(path)
    ? `${path}?${new URLSearchParams(query).get("child") ?? ""}`
    : href;
}

/** The trail at `target`: a step that is already there is gone back to, else it is added. */
export function breadcrumbTrail(trail: Crumb[], target: Crumb): Crumb[] {
  let existing = trail.findIndex((crumb) => crumb.href === target.href);
  if (existing < 0)
    existing = trail.findIndex(
      (crumb) => placeOf(crumb.href) === placeOf(target.href),
    );
  return existing < 0 ? [...trail, target] : trail.slice(0, existing + 1);
}

/** An address's path, query and tab (its hash) apart, as the router takes them. */
export function addressOf(href: string) {
  const [address, hash] = href.split("#");
  const [to, query = ""] = address.split("?");
  return {
    to,
    search: () => Object.fromEntries(new URLSearchParams(query)),
    hash,
  };
}

/** Where a row of a list opens. */
export function rowHref(
  trail: Pick<RecordTrail, "route" | "routeField" | "parent">,
  row: Record<string, unknown>,
): string {
  if (trail.routeField) return String(row[trail.routeField]);
  const owner = trail.parent && row[trail.parent.field];
  return owner != null
    ? `${trail.parent!.route}/${String(owner)}?view=workspace&child=${String(row.id)}`
    : `${trail.route}/${String(row.id)}`;
}

/**
 * The trail a list gives the record it opens. Its earlier steps are label and address only: a
 * step that kept its own trail would double the history state with every record opened.
 */
export function listTrail(trail: RecordTrail): RecordTrail {
  const crumbs = trail.crumbs?.map(({ label, href }) => ({ label, href }));
  return { ...trail, crumbs };
}

/** The steps before the record the pager moves to: the page's own where it has them. */
export function pagedCrumbs(crumbs: Crumb[], live: Crumb[]): Crumb[] {
  return crumbs.map(
    (crumb) => live.find((step) => step.href === crumb.href) ?? crumb,
  );
}

/** The trail after an address that only points on (`from`) opened the record's page at `to`. */
export function landedTrail(
  trail: Crumb[] | undefined,
  from: string,
  to: string,
): Crumb[] | undefined {
  const last = trail?.at(-1);
  return last && last.href.split(/[?#]/)[0] === from
    ? breadcrumbTrail(trail!.slice(0, -1), { ...last, href: to })
    : trail;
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

/** The router leaves the page where it is when the address names a tab: a page that is opened
 * stands at its top all the same. A return, a reload and a tab of the same page are left alone. */
export function opensAtTop(
  from: { pathname: string; searchStr: string } | undefined,
  to: { pathname: string; searchStr: string; hash: string },
) {
  return (
    from !== undefined &&
    to.hash.startsWith("tab=") &&
    ["PUSH", "REPLACE"].includes(lastAction) &&
    (from.pathname !== to.pathname || from.searchStr !== to.searchStr)
  );
}

/** The menu groups that are not apps (menu.py): they are drawn on the right of the header. */
export const ATTENTION_GROUP = "attention";
export const ACCOUNT_GROUP = "account";
/** The groups drawn as apps: not those the header shows as an item of its own (`systray`). */
export const appsOf = <T extends { key: string }>(groups: T[]): T[] =>
  groups.filter(
    (group) =>
      ![
        ATTENTION_GROUP,
        ACCOUNT_GROUP,
        ...registry.category("systray").names(),
      ].includes(group.key),
  );

interface AppPages {
  key: string;
  items: { route: string; action: { child_routes?: string[] } }[];
}

/** Which app a page is in, as Odoo decides it: the first step of the trail that is in an app says
 * so; a page in several apps keeps the last one used; a page in none keeps the last one too. */
export function appOf<T extends AppPages>(
  trail: Crumb[],
  apps: T[],
  last: string | null,
): T | undefined {
  const lastUsed = apps.find((app) => app.key === last);
  for (const { href } of trail) {
    const path = href.split(/[?#]/)[0];
    const owners = apps.filter((app) =>
      app.items.some((item) =>
        [item.route, ...(item.action.child_routes ?? [])].some(
          (route) => path === route || path.startsWith(route + "/"),
        ),
      ),
    );
    if (owners.length)
      return lastUsed && owners.includes(lastUsed) ? lastUsed : owners[0];
  }
  return lastUsed;
}

// The last app is a hint, kept for the tab; blocked storage is ignored.
const LAST_APP = "shiso.app";
export function lastApp(): string | null {
  try {
    return sessionStorage.getItem(LAST_APP);
  } catch {
    return null;
  }
}
export function rememberApp(key: string) {
  try {
    sessionStorage.setItem(LAST_APP, key);
  } catch {
    /* blocked storage: the address still says which app */
  }
}
export function forgetApp() {
  try {
    sessionStorage.removeItem(LAST_APP);
  } catch {
    /* nothing was kept */
  }
}

/** New state for the page that is shown: its address is written again. A page that has arrived
 * stays where the person has scrolled it to; one still arriving goes to its top, as the router
 * does. The router would go to the top either way; only its own `navigate` can say otherwise, and
 * this sets what that sets (`test_envlists_repair_e2e` fails if an upgrade moves it). Nothing is
 * written once the history names another page: that would overwrite the other page's entry. */
export function rewriteAddress(router: object, href: string, state: unknown) {
  const {
    history,
    state: routerState,
    _scroll,
  } = router as {
    history: {
      location?: { href: string; state: { __TSR_index?: number } };
      replace: (path: string, state?: unknown) => void;
    };
    state?: { resolvedLocation?: { href: string } };
    _scroll?: { n: boolean };
  };
  const at = history.location;
  // While a Back waits for a save, the browser is already on the entry before and `at` is not.
  const index = window.history.state?.__TSR_index;
  if (
    at &&
    (at.href !== href ||
      (index !== undefined && index !== at.state.__TSR_index))
  )
    return;
  if (_scroll && routerState?.resolvedLocation?.href === href)
    _scroll.n = false;
  history.replace(href, state);
}

/** A list's page as its pager walks it. A line that opens a list (`list_label`) is no record;
 * `folded` is how many such lines the whole list has. */
export function records(
  page: import("./view-types").ListPage & { folded?: number },
) {
  return {
    ...page,
    count: page.count - (page.folded ?? 0),
    results: page.results.filter((row) => !row.list_label),
  };
}

/** What an item's action puts into its address: the parameters of a list. Those of a client page
 * come to it with its permission check. */
export function searchOf(action: {
  type: string;
  parameters: Record<string, string>;
}) {
  return action.type === "client" ? {} : action.parameters;
}
