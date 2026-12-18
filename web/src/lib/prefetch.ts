import { useMemo, type PointerEvent } from "react";
import type { QueryClient } from "@tanstack/react-query";
import { useServices, type Services } from "./services";
import { PREFETCH_INTENT_MS, STALE_SLOW_MS } from "./limits";
import { loadViews, recordQuery } from "./view-data";

const ended = new WeakSet<QueryClient>();
/** Sign out has started: stop reads that would reach the server after the session is gone. */
export function endPrefetching(queryClient: QueryClient) {
  ended.add(queryClient);
  void queryClient.cancelQueries();
}

/** The one prefetch helper (U5r3a). Everything that links to a record or a page calls `record`
 * or `path` when the pointer or focus arrives. Only the last target of a quick sweep is fetched
 * (each call replaces the pending one), reads are `background` requests (they are not the person
 * being active), and a fresh query is not read again (prefetchQuery honours staleTime). */
export function createPrefetch(
  {
    queryClient,
    viewCache,
    navigation,
  }: Pick<Services, "queryClient" | "viewCache" | "navigation">,
  delay = PREFETCH_INTENT_MS,
) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const later = (run: (client: QueryClient) => unknown) => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!ended.has(queryClient)) void run(queryClient);
    }, delay);
  };
  const views = (slug: string) =>
    queryClient.prefetchQuery({
      queryKey: ["views", slug],
      queryFn: () => loadViews(slug, viewCache, true),
      staleTime: STALE_SLOW_MS,
      retry: false,
    });
  return {
    /** A record whose endpoint is known (a list row, a card, the record pager). */
    record: (endpoint: string, id: string | number) =>
      later((client) => client.prefetchQuery(recordQuery(endpoint, id, true))),
    /** An app route (`/hosts/3`, `/projects`): its view metadata, and its record when it names one.
     * The lazy route chunk itself is preloaded by the router (`defaultPreload: "intent"`). */
    path: (href: string) =>
      later(async (client) => {
        const [, slug, id] = href.split("?")[0].split("/");
        // Only model pages have view metadata; a client action page (Attention, Security) has none.
        const known = navigation.apps
          .flatMap((app) => app.items)
          .some(
            (item) =>
              item.route === `/${slug}` && item.action.type !== "client",
          );
        if (!slug || !known) return;
        await views(slug);
        const endpoint = client.getQueryData<{
          resource?: { endpoint: string };
        }>(["views", slug])?.resource?.endpoint;
        if (id && id !== "new" && endpoint)
          await client.prefetchQuery(recordQuery(endpoint, id, true));
      }),
  };
}

/** The helper bound to the app's services, plus props for a link: pointer enter (not a touch,
 * which the router already preloads on touchstart) and focus. */
export function usePrefetch() {
  const { queryClient, viewCache, navigation } = useServices();
  return useMemo(() => {
    const prefetch = createPrefetch({ queryClient, viewCache, navigation });
    const on = (start: () => void) => ({
      onPointerEnter: (event: PointerEvent) => {
        if (event.pointerType !== "touch") start();
      },
      onFocus: start,
    });
    return {
      ...prefetch,
      onPath: (href: string) => on(() => prefetch.path(href)),
    };
  }, [queryClient, viewCache, navigation]);
}
