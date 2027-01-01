import { useMemo, type PointerEvent } from "react";
import type { QueryClient } from "@tanstack/react-query";
import { useServices, type Services } from "./services";
import { PREFETCH_INTENT_MS } from "./limits";
import {
  arrivalReads,
  columnsQuery,
  groupsQuery,
  clientActionQuery,
  clientModuleQuery,
  collectionViews,
  listQuery,
  recordQuery,
  relatedQuery,
  smartButtonSearch,
  viewsQuery,
  workspaceQueries,
} from "./view-data";
import { preferencesQuery } from "./interface-state";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
  ViewNode,
} from "./view-types";

/** The code a field of a page's first tab draws with, if it is loaded on demand. */
export type PartCode = (field: ViewNode) => PromiseLike<unknown> | undefined;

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
  services: Pick<Services, "queryClient" | "viewCache" | "navigation" | "data">,
  delay = PREFETCH_INTENT_MS,
) {
  const { queryClient, viewCache, navigation, data } = services;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const later = (run: (client: QueryClient) => unknown) => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!ended.has(queryClient)) void run(queryClient);
    }, delay);
  };
  /** A model page's reads: its view metadata, then its record, or its list. `search` (a loader
   * passes it) asks for the list too. Never throws: the page shows its own errors. */
  const warm = async (
    client: QueryClient,
    slug: string,
    id: string | undefined,
    background: boolean,
    config?: ModelConfig | Promise<ModelConfig | undefined>,
    search?: string,
    code?: PartCode,
  ) => {
    const [, loaded] = await Promise.all([
      client.prefetchQuery(viewsQuery(slug, viewCache, background)),
      config,
    ]);
    const page =
      loaded ?? client.getQueryData<ViewMetadata>(["views", slug])?.resource;
    if (!page || id === "new") return;
    if (id) {
      const meta = client.getQueryData<ViewMetadata>(["views", slug]);
      const spec = meta?.workspace;
      const reads: PromiseLike<unknown>[] = [
        client.prefetchQuery(recordQuery(page.endpoint, id, background)),
      ];
      // A workspace opens with its children and their metadata: the loader holds the screen for
      // those too, so no blank frame shows between the pages.
      if (
        spec &&
        search &&
        new URLSearchParams(search).get("view") === "workspace"
      ) {
        const [children, views] = workspaceQueries(
          services,
          spec,
          page.model,
          id,
        );
        reads.push(client.prefetchQuery(children), client.prefetchQuery(views));
        // The chosen item draws beside them, so its record is part of the same step.
        const child = new URLSearchParams(search).get("child");
        if (child)
          reads.push(
            client.prefetchQuery(
              recordQuery(spec.resource.endpoint, child, background),
            ),
          );
      }
      // The rows of the related tab a page opens on are drawn with it, so they are too, also in a
      // workspace that shows the record itself: later they would push down what stands below.
      const tab = meta?.form?.children?.find((node) => node.type === "tab");
      const child = new URLSearchParams(search).get("child");
      for (const field of (!child && tab?.children) || []) {
        if (field.related)
          reads.push(client.prefetchQuery(relatedQuery(field, id, background)));
        const part = code?.(field);
        if (part) reads.push(part);
        const own = code && arrivalReads.get(field.widget ?? "");
        if (own) reads.push(afterRecord(client, page.endpoint, id, own));
      }
      // A plain record page draws its smart buttons' counts, so they are read in the same step.
      if (
        meta &&
        !(spec && new URLSearchParams(search).get("view") === "workspace")
      )
        reads.push(smartCounts(client, meta, page.endpoint, id, background));
      return Promise.all(reads);
    }
    if (search === undefined) return;
    // A list that can also be cards waits for the saved choice, so the loader does too.
    const modes = client.getQueryData<ViewMetadata>(["views", slug])?.view_mode;
    await Promise.all([
      ...(collectionViews(modes).length > 1
        ? [client.prefetchQuery(preferencesQuery)]
        : []),
      client.prefetchQuery(columnsQuery(page.model)),
      new URLSearchParams(search).has("group_by")
        ? client.prefetchQuery(groupsQuery(page.endpoint, search))
        : client.prefetchQuery(listQuery(page.endpoint, search)),
    ]);
  };
  const afterRecord = async (
    client: QueryClient,
    endpoint: string,
    id: string,
    read: (record: RecordData, client: QueryClient) => Promise<unknown>,
  ) => {
    const query = recordQuery(endpoint, id);
    await client.prefetchQuery(query);
    const record = client.getQueryData<RecordData>(query.queryKey);
    if (record) await read(record, client);
  };
  const smartCounts = async (
    client: QueryClient,
    meta: ViewMetadata,
    endpoint: string,
    id: string,
    background: boolean,
  ) => {
    // prefetchQuery never throws: a record the caller may not read stays unread and unanswered here.
    await client.prefetchQuery(recordQuery(endpoint, id, background));
    const record = client.getQueryData<RecordData>(
      recordQuery(endpoint, id, background).queryKey,
    );
    if (!record || !meta.form) return;
    const buttons = (node: ViewNode): ViewNode[] => [
      ...(node.type === "smartbutton" ? [node] : []),
      ...(node.children ?? []).flatMap(buttons),
    ];
    await Promise.all(
      buttons(meta.form).flatMap((node) => {
        const action = meta.actions.find((item) => item.key === node.action);
        return action
          ? [
              client.prefetchQuery(
                listQuery(
                  action.endpoint,
                  smartButtonSearch(action, record).search,
                ),
              ),
            ]
          : [];
      }),
    );
  };
  const loadClient = async (tag: string, route: string, search: string) => {
    const check = clientActionQuery({ data }, tag, route);
    await queryClient.prefetchQuery({ ...check, staleTime: 0 });
    if (queryClient.getQueryState(check.queryKey)?.status !== "success") return;
    const module = await queryClient.ensureQueryData(clientModuleQuery(tag));
    const { parameters } = queryClient.getQueryData(check.queryKey)!;
    await Promise.all(
      module?.queries?.(
        { data, navigation },
        queryClient,
        search,
        parameters,
      ) ?? [],
    );
  };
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
        if (slug && known) await warm(client, slug, id, true);
      }),
    /** The route loader (decision 0175): the same reads, awaited, so the router keeps the screen
     * until the next one has its data. `config` is the page's own; a generic page has none. */
    load: (
      pathname: string,
      search: string,
      config?: ModelConfig | Promise<ModelConfig | undefined>,
      code?: PartCode,
    ) => {
      // A client page has no view metadata: its first read is the permission check, taken fresh
      // here; once allowed, the reads its module names (`queries`) are awaited too.
      const client = navigation.apps
        .flatMap((app) => app.items)
        .find(
          (item) => item.route === pathname && item.action.type === "client",
        );
      if (client) return loadClient(client.action.tag!, client.route, search);
      const [, slug, id] = pathname.split("/");
      return warm(queryClient, slug, id, false, config, search, code);
    },
  };
}

/** The helper bound to the app's services, plus props for a link: pointer enter (not a touch,
 * which the router already preloads on touchstart) and focus. */
export function usePrefetch() {
  const { queryClient, viewCache, navigation, data } = useServices();
  return useMemo(() => {
    const prefetch = createPrefetch({
      queryClient,
      viewCache,
      navigation,
      data,
    });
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
  }, [queryClient, viewCache, navigation, data]);
}
