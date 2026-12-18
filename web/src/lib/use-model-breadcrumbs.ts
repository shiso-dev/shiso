import { useEffect } from "react";
import { useLocation, useRouter } from "@tanstack/react-router";
import type { ModelConfig } from "./view-types";
export function useModelBreadcrumbs(
  config: ModelConfig,
  id: string,
  ready: boolean,
  parent?: { label: string; route: string },
) {
  const location = useLocation();
  const router = useRouter();
  useEffect(() => {
    if (!ready || location.state.breadcrumbs?.length) return;
    // A page leaving for another route still renders once with the new location.
    if (
      location.pathname !== config.route &&
      !location.pathname.startsWith(config.route + "/")
    )
      return;
    router.history.replace(location.href, {
      ...location.state,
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
    location.state.breadcrumbs,
    router,
  ]);
}
