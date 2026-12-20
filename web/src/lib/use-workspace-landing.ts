import { usePageLocation } from "./use-page-location";
import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useServices } from "./services";
import type { ListPage, ViewMetadata } from "./view-types";

/** After a server's first scan its address opens the workspace (decision 0110): the workspace
 * declares an endpoint whose first row names the route, for the person who started the scan. A
 * record opened with an explicit `view` is never redirected. Returns whether the answer is
 * still pending. */
export function useWorkspaceLanding(
  model: string,
  id: string,
  spec: ViewMetadata["workspace"],
  explicitView: boolean,
) {
  const services = useServices();
  const location = usePageLocation();
  const navigate = useNavigate();
  const enabled = Boolean(spec?.landing && id && id !== "new" && !explicitView);
  const landing = useQuery({
    queryKey: ["landing", model, id],
    queryFn: () =>
      services.data.read<ListPage>(
        `${spec!.landing}&${spec!.parent_filter}=${id}`,
      ),
    enabled,
    staleTime: 0,
    retry: false,
  });
  const route = landing.data?.results[0]?.landing;
  useEffect(() => {
    if (typeof route !== "string" || !route.startsWith("/")) return;
    const target = new URL(route, window.location.origin);
    void navigate({
      to: target.pathname,
      search: () => Object.fromEntries(target.searchParams),
      replace: true,
      state: { ...location.state, navigationKind: "menu", pointer: false },
    });
  }, [route]);
  return enabled && landing.isPending;
}
