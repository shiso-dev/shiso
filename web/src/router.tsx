import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  type RouterHistory,
} from "@tanstack/react-router";
import { Shell } from "./components/Shell";
import { NotFound } from "./components/NotFound";
import { RouteError } from "./components/ErrorBoundary";
import { PREFETCH_INTENT_MS } from "./lib/limits";
import { installPageTransition } from "./lib/use-page-transition";

declare global {
  interface Window {
    /** Set by lib/back-layers.ts once a layer is open. */
    layerPop?: (event: PopStateEvent) => void;
  }
}
// A layer's Back must not reach the router, and listeners run in the order they were added.
window.addEventListener("popstate", (event) => window.layerPop?.(event), true);

export function makeRouter(history?: RouterHistory) {
  const root = createRootRoute({
    validateSearch: (search: Record<string, unknown>) =>
      Object.fromEntries(
        Object.entries(search).map(([key, value]) => [key, String(value)]),
      ),
    component: Shell,
    notFoundComponent: NotFound,
  });
  const routeTree = root.addChildren([
    createRoute({
      getParentRoute: () => root,
      path: "/settings",
      component: () => null,
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/$model",
      component: lazyRouteComponent(
        () => import("./components/views/GenericModelPage"),
      ),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/$model/$id",
      component: lazyRouteComponent(
        () => import("./components/views/GenericModelPage"),
      ),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/",
      component: lazyRouteComponent(
        () => import("./components/actions/StartPage"),
      ),
    }),
    ...["/attention", "/preferences", "/security", "/service-accounts"].map(
      (path) =>
        createRoute({
          getParentRoute: () => root,
          path,
          component: lazyRouteComponent(
            () => import("./components/actions/ClientActionPage"),
          ),
        }),
    ),
    createRoute({
      getParentRoute: () => root,
      path: "/actions/$tag",
      component: lazyRouteComponent(
        () => import("./components/actions/ClientActionPage"),
      ),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/design/components",
      component: lazyRouteComponent(() => import("./features/design/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/clients",
      component: lazyRouteComponent(() => import("./features/clients/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/projects",
      component: lazyRouteComponent(() => import("./features/projects/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/environments",
      component: lazyRouteComponent(
        () => import("./features/environments/page"),
      ),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/resources",
      component: lazyRouteComponent(() => import("./features/resources/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/hosts",
      component: lazyRouteComponent(() => import("./features/hosts/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/discovery",
      component: lazyRouteComponent(() => import("./features/discovery/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/operations",
      component: lazyRouteComponent(() => import("./features/operations/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/clients/$id",
      component: lazyRouteComponent(() => import("./features/clients/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/projects/$id",
      component: lazyRouteComponent(() => import("./features/projects/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/environments/$id",
      component: lazyRouteComponent(
        () => import("./features/environments/page"),
      ),
    }),
    ...["/resources/$id", "/discovery/$id"].map((path) =>
      createRoute({
        getParentRoute: () => root,
        path,
        component: lazyRouteComponent(
          () => import("./features/resources/page"),
        ),
      }),
    ),
    createRoute({
      getParentRoute: () => root,
      path: "/hosts/$id",
      component: lazyRouteComponent(() => import("./features/hosts/page")),
    }),
    createRoute({
      getParentRoute: () => root,
      path: "/operations/$id",
      component: lazyRouteComponent(() => import("./features/operations/page")),
    }),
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
  });
  installPageTransition(router);
  return router;
}
