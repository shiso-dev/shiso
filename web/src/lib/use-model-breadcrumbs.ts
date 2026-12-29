import { usePageLocation } from "./use-page-location";
import { useEffect } from "react";
import { useRouter } from "@tanstack/react-router";
import type { ModelConfig } from "./view-types";
import { rewriteAddress } from "./navigation";
export function useModelBreadcrumbs(
  config: ModelConfig,
  id: string,
  ready: boolean,
  parent?: { label: string; route: string },
) {
  const location = usePageLocation();
  const router = useRouter();
  useEffect(() => {
    // A page drawn with its data at once (0175) writes its own trail in this same commit, and a
    // child's effect runs first: read the history, not this render's location, so it is kept.
    const now = router.history.location;
    // The address has moved on (a page is loading): writing the shown one back would cancel it.
    if (!ready || now.href !== location.href || now.state.breadcrumbs?.length)
      return;
    // A page leaving for another route still renders once with the new location.
    if (
      location.pathname !== config.route &&
      !location.pathname.startsWith(config.route + "/")
    )
      return;
    rewriteAddress(router, location.href, {
      ...location.state,
      trailWrite: true,
      breadcrumbs: [
        // A workspace child's own list is reached through its parent, so there is a way back.
        ...(parent && !id ? [{ label: parent.label, href: parent.route }] : []),
        { label: config.label, href: config.route },
        ...(id
          ? [{ label: id === "new" ? "New" : "Details", href: location.href }]
          : []),
      ],
    });
  }, [
    ready,
    parent,
    config.label,
    config.route,
    id,
    location.href,
    location.pathname,
    location.state,
    router,
  ]);
}
