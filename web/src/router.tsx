import type { ComponentType } from "react";
import {
  createRootRouteWithContext,
  createRoute,
  createRouter,
  lazyRouteComponent,
  redirect,
  type RouterHistory,
} from "@tanstack/react-router";
import { Shell } from "./components/Shell";
import { FirstFrame } from "./components/FirstFrame";
import { NotFound } from "./components/NotFound";
import { RouteError } from "./components/ErrorBoundary";
import { PREFETCH_INTENT_MS } from "./lib/limits";
import { opensAtTop, trackArrival } from "./lib/navigation";
import type { createPrefetch } from "./lib/prefetch";
import { loadPart, loadViews } from "./components/views/CollectionView";
import type { ModelConfig } from "./lib/view-types";

declare global {
  interface Window {
    /** Set by lib/back-layers.ts once a layer is open. */
    layerPop?: (event: PopStateEvent) => void;
    /** Loads a whole page once closing layers can no longer cancel that. Set there too. */
    layerLeave?: (load: () => void) => void;
  }
}
// A layer's Back must not reach the router, and listeners run in the order they were added.
window.addEventListener("popstate", (event) => window.layerPop?.(event), true);

export interface RouterContext {
  /** The reads a page needs, awaited so the router keeps the old screen meanwhile (0175). */
  load?: ReturnType<typeof createPrefetch>["load"];
}

export function makeRouter(history?: RouterHistory) {
  // A reload keeps the state of the entry it stood on: the spare entries of layers that are gone
  // with the old page are left at once (lib/back-layers.ts).
  const { __layer: spare, ...state } = window.history.state ?? {};
  if (spare) {
    // The entry below may be older: a replace under a layer wrote the spare entry only.
    const href = window.location.href;
    window.addEventListener(
      "popstate",
      () =>
        History.prototype.replaceState.call(window.history, state, "", href),
      { once: true, capture: true },
    );
    window.history.go(-spare);
  }
  const root = createRootRouteWithContext<RouterContext>()({
    validateSearch: (search: Record<string, unknown>) =>
      Object.fromEntries(
        Object.entries(search).map(([key, value]) => [key, String(value)]),
      ),
    component: Shell,
    notFoundComponent: () => <NotFound />,
  });
  // The address the pages' loader read last.
  let loaded = "";
  /** A page that reads data: the router holds the current screen until its first reads are in. */
  const page = (
    path: string,
    module: () => Promise<{ default: ComponentType; config?: ModelConfig }>,
  ) =>
    createRoute({
      getParentRoute: () => root,
      path,
      component: lazyRouteComponent(module),
      loaderDeps: ({ search }) => search,
      // Writing the trail into the history is not an arrival: without this the loader reads a
      // page that just failed a second time. Every other navigation loads as usual.
      shouldReload: ({ cause, location }) =>
        cause === "stay" &&
        location.pathname + location.searchStr === loaded &&
        location.state.trailWrite
          ? false
          : undefined,
      loader: async ({ context, location, preload }) => {
        if (!preload) loaded = location.pathname + location.searchStr;
        // The view chunks, the page chunk and the page's reads all start at once, so the swap
        // is one step and nothing waits on another.
        await Promise.all([
          context.load?.(
            location.pathname,
            location.searchStr,
            module().then((loaded) => loaded.config),
            loadPart,
          ),
          ...loadViews(location.pathname, location.searchStr),
        ]);
      },
    });
  /** A page without reads. Its loader waits for its code all the same: code that does not arrive
   * then reaches RouteError, where the lazy component alone would reload into the browser's own
   * "no connection" page. */
  const plain = (module: () => Promise<{ default: ComponentType }>) => ({
    component: lazyRouteComponent(module),
    loader: async () => void (await module()),
  });
  /** A client page's loader reads its permission check, so the screen is held meanwhile. */
  const clientLoader = async ({
    context,
    location,
  }: {
    context: RouterContext;
    location: { pathname: string; searchStr: string };
  }) => {
    // The page chunk registers the client pages; the loader needs them to name the page's reads.
    await import("./components/actions/registry");
    return context.load?.(location.pathname, location.searchStr);
  };
  const routeTree = root.addChildren([
    createRoute({
      getParentRoute: () => root,
      path: "/settings",
      component: () => null,
    }),
    // The old Alerts address opens the Rules list.
    createRoute({
      getParentRoute: () => root,
      path: "/alerts",
      beforeLoad: () => {
        throw redirect({ to: "/alert-rules" });
      },
    }),
    page("/$model", () => import("./components/views/GenericModelPage")),
    page("/$model/$id", () => import("./components/views/GenericModelPage")),
    createRoute({
      getParentRoute: () => root,
      path: "/",
      ...plain(() => import("./components/actions/StartPage")),
    }),
    ...["/attention", "/preferences", "/security", "/settings/$section"].map(
      (path) =>
        createRoute({
          getParentRoute: () => root,
          path,
          component: lazyRouteComponent(
            () => import("./components/actions/ClientActionPage"),
          ),
          loader: clientLoader,
        }),
    ),
    createRoute({
      getParentRoute: () => root,
      path: "/actions/$tag",
      component: lazyRouteComponent(
        () => import("./components/actions/ClientActionPage"),
      ),
      loader: clientLoader,
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/design/components",
      component: lazyRouteComponent(() => import("./features/design/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/home",
      ...plain(() => import("./components/HomePage")),
    }),
    page("/clients", () => import("./features/clients/page")),
    page("/projects", () => import("./features/projects/page")),
    page("/environments", () => import("./features/environments/page")),
    page("/hosts", () => import("./features/hosts/page")),
    page("/discovery", () => import("./features/discovery/page")),
    page("/operations", () => import("./features/operations/page")),
    page("/clients/$id", () => import("./features/clients/page")),
    page("/projects/$id", () => import("./features/projects/page")),
    page("/environments/$id", () => import("./features/environments/page")),
    page("/hosts/$id", () => import("./features/hosts/page")),
    page("/operations/$id", () => import("./features/operations/page")),
    // A resource has no data page: its address redirects (decision 0127), so it has no loader.
    ...["/resources", "/resources/$id", "/discovery/$id"].map((path) =>
      createRoute({
        getParentRoute: () => root,
        path,
        ...plain(() => import("./features/resources/page")),
      }),
    ),
  ]);
  const router = createRouter({
    parseSearch: (search) => Object.fromEntries(new URLSearchParams(search)),
    stringifySearch: (search) => {
      const params = new URLSearchParams(
        Object.entries(search)
          .filter(([, value]) => value != null)
          .map(([key, value]) => [key, String(value)]),
      );
      return params.size ? `?${params}` : "";
    },
    routeTree,
    history,
    defaultPreload: "intent",
    defaultPreloadDelay: PREFETCH_INTENT_MS,
    defaultPreloadStaleTime: 0,
    scrollRestoration: true,
    defaultErrorComponent: RouteError,
    // Decision 0175: only the first load shows a pending page, so the app frame appears at
    // once. Once the first page is in, a load keeps the current screen: the shell's indicator
    // speaks for it.
    defaultPendingMs: 0,
    defaultPendingComponent: FirstFrame,
  });
  const stopFirstLoad = router.subscribe("onResolved", () => {
    router.update({ defaultPendingMs: Infinity });
    stopFirstLoad();
  });
  trackArrival(router.history);
  router.subscribe("onRendered", ({ fromLocation, toLocation }) => {
    if (opensAtTop(fromLocation, toLocation)) window.scrollTo(0, 0);
  });
  return router;
}
