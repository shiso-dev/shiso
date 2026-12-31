import {
  queryOptions,
  useQueries,
  type QueryClient,
  type QueryKey,
  type UseQueryOptions,
  type UseQueryResult,
} from "@tanstack/react-query";
import type { ComponentType } from "react";
import { readJSON } from "../api/client";
import { refetching } from "./background";
import { groupsInterval, readGroups, rowsInterval } from "./live";
import type {
  ListPage,
  RecordData,
  ViewAction,
  ViewMetadata,
  ViewNode,
} from "./view-types";
import { CLIENT_ACTION_GC_MS, STALE_FRESH_MS, STALE_SLOW_MS } from "./limits";
import type { Services } from "./services";
import { recordPath } from "../api/model-path";
import { registry } from "./registry";

/** What a field of a page's first tab reads for itself, once the record is in: a widget registers
 * it, and the route loader waits for it. */
export const arrivalReads =
  registry.category<
    (record: RecordData, client: QueryClient) => Promise<unknown>
  >("arrival_reads");

/** A read the route loader made, on a page that stays while the read's address changes. `useQuery`
 * asks again for a failed read when its key changes, whatever `retryOnMount` says; `useQueries`
 * gives each address its own observer, which leaves the failure the loader just had as it is, so
 * it is not asked for twice and no empty page stands meanwhile (0175). */
export function useLoaded<T, K extends QueryKey>(
  options: UseQueryOptions<T, Error, T, K>,
  enabled = true,
): UseQueryResult<T> | undefined {
  const reads = enabled ? [{ ...options, retryOnMount: false }] : [];
  return useQueries({ queries: reads as UseQueryOptions[] })[0] as
    UseQueryResult<T> | undefined;
}

// The order of the buttons; which view opens first is the action's view_mode.
export const VIEWS = { list: "List", card: "Cards" } as const;
export type CollectionViewName = keyof typeof VIEWS;

/** The card and list entries of an action's view_mode, in order: the one place that set is named. */
export const collectionViews = (viewMode: string[] = []) =>
  viewMode.filter((view): view is CollectionViewName =>
    Object.hasOwn(VIEWS, view),
  );

export function columnsQuery(model: string) {
  return queryOptions({
    queryKey: ["columns", model],
    queryFn: () =>
      readJSON<{ columns: string[] }>(
        `/api/v1/view-preferences/${encodeURIComponent(model)}`,
      ),
    staleTime: STALE_SLOW_MS,
  });
}

export function groupsQuery(endpoint: string, search: string) {
  const params = new URLSearchParams(search);
  params.set("timezone", Intl.DateTimeFormat().resolvedOptions().timeZone);
  for (const key of [...params.keys()]) {
    if (
      key === "expanded" ||
      key === "cursor" ||
      key === "start" ||
      key.startsWith("group_")
    ) {
      if (key !== "group_by") params.delete(key);
    }
  }
  return queryOptions({
    queryKey: ["groups", endpoint, params.toString()],
    queryFn: (context) => readGroups(endpoint, params, context),
    refetchInterval: (query) => groupsInterval(query.state.data),
    staleTime: STALE_FRESH_MS,
  });
}

export function listQuery(endpoint: string, search = "") {
  return queryOptions({
    queryKey: ["list", endpoint, search],
    queryFn: (context) =>
      readJSON<ListPage>(endpoint + search, refetching(context)),
    refetchInterval: (query) => rowsInterval(endpoint, query.state.data),
    staleTime: STALE_FRESH_MS,
  });
}
/** `prefetch` marks a read nobody asked for yet (the pointer rests on a row). */
export function recordQuery(
  endpoint: string,
  id: string | number,
  prefetch = false,
) {
  return queryOptions({
    queryKey: ["record", endpoint, String(id)],
    queryFn: (context) =>
      readJSON<import("./view-types").RecordData>(
        recordPath(endpoint, id),
        prefetch || refetching(context),
      ),
    staleTime: STALE_FRESH_MS,
  });
}
export const LATEST_ROWS = 5;
export const TABLE_ROWS = 100;
/** The rows of a related tab, from the other model's own list. The tab and the route loader share
 * it, so a table is there when its page is. */
export function relatedQuery(node: ViewNode, id: unknown, background = false) {
  const endpoint = node.related!.endpoint;
  const query = new URLSearchParams({
    [node.target_filter!]: String(id),
    ...(node.ordering ? { ordering: node.ordering } : {}),
    page_size: String(node.table ? TABLE_ROWS : LATEST_ROWS),
  }).toString();
  return queryOptions({
    queryKey: ["related-records", endpoint, query],
    // to show the worst first, all of them are needed, not the first hundred by name
    queryFn: (context) => {
      const read = (url: string) =>
        readJSON<ListPage>(url, background || refetching(context));
      return node.rank
        ? readPages(`${endpoint}?${query}`, read)
        : read(`${endpoint}?${query}`);
    },
    refetchInterval: (query) => rowsInterval(endpoint, query.state.data),
    retry: false,
  });
}
/** A workspace's own reads besides its record: the children (every scoped cursor page, kept apart
 * from the ordinary list caches) and the children's view metadata. The workspace and the route
 * loader share them (decision 0175), so the screen is held until they are in. */
/** Every row of a list, page by page, for a view that orders them itself. */
export async function readPages(
  first: string,
  read: (url: string) => Promise<ListPage>,
): Promise<ListPage> {
  let url: string | null = first;
  const rows: RecordData[] = [];
  while (url) {
    const page: ListPage = await read(url);
    rows.push(...page.results);
    url = page.next;
  }
  return { count: rows.length, next: null, previous: null, results: rows };
}
export function workspaceQueries(
  { data, viewCache }: Pick<Services, "data" | "viewCache">,
  spec: NonNullable<ViewMetadata["workspace"]>,
  model: string,
  id: string,
) {
  const first = `${spec.resource.endpoint}?${new URLSearchParams({ [spec.parent_filter]: id, page_size: "100" })}`;
  return [
    queryOptions({
      queryKey: [
        "list",
        spec.resource.endpoint,
        "workspace",
        model,
        spec.parent_filter,
        id,
      ],
      queryFn: (context) =>
        readPages(first, (url) =>
          data.read<ListPage>(url, refetching(context)),
        ),
      staleTime: STALE_FRESH_MS,
    }),
    viewsQuery(spec.model, viewCache),
  ] as const;
}
/** A page's view metadata, keyed by its route slug; the page, its prefetch and its loader share it. */
export function viewsQuery(
  slug: string,
  cache: Map<string, ViewMetadata>,
  background = false,
) {
  return queryOptions({
    queryKey: ["views", slug],
    queryFn: () => loadViews(slug, cache, background),
    staleTime: STALE_SLOW_MS, // view metadata changes only on deploy
    retry: false,
  });
}
export async function loadViews(
  model: string,
  cache: Map<string, ViewMetadata>,
  background = false,
) {
  const payload = await readJSON<ViewMetadata>(
    `/api/v1/views/${encodeURIComponent(model)}`,
    background,
  );
  const cached = cache.get(payload.hash);
  if (cached) return cached;
  cache.set(payload.hash, payload);
  return payload;
}
export function pageAddress(link: string, route: string, start: number) {
  const params = new URL(link, window.location.origin).searchParams;
  // page one is the address without a page, so what is new at the top shows there
  if (start > 0) params.set("start", String(start));
  else ["cursor", "start"].forEach((key) => params.delete(key));
  return { route, search: Object.fromEntries(params) };
}

/** A client page's permission check (decision 0175). The route loader reads it fresh on every
 * arrival; the page shows what the loader read, and refetches when it goes stale or is invalidated. */
export function clientActionQuery(
  { data }: Pick<Services, "data">,
  tag: string,
  route: string,
) {
  return queryOptions({
    queryKey: ["client-action", tag, route],
    queryFn: () =>
      data.read<{
        type: string;
        tag: string;
        parameters: Record<string, string>;
      }>(
        `/api/v1/client-actions/${encodeURIComponent(tag)}?${new URLSearchParams({ route })}`,
      ),
    gcTime: CLIENT_ACTION_GC_MS,
    retry: false,
  });
}

/** What a client page's module gives the loader (decision 0175): the page, and the reads it needs
 * on arrival, so the router keeps the screen being left until the page's own data is in. */
export interface ClientActionModule {
  default: ComponentType<{ parameters: Record<string, string> }>;
  queries?: (
    services: Pick<Services, "data" | "navigation">,
    queryClient: QueryClient,
    search: string,
    /** What the permission check gave the page. */
    parameters: Record<string, string>,
  ) => Promise<unknown>[];
}

/** A registered page's module, imported once the permission check allows it. The loader ensures
 * it and the page reads the same query, so the page draws without suspending after the swap. */
export const clientModuleQuery = (tag: string) =>
  queryOptions({
    queryKey: ["client-module", tag],
    queryFn: async () =>
      (await registry
        .category<() => Promise<ClientActionModule>>("actions")
        .get(tag)?.()) ?? null,
  });

/** The list a smart button counts: its action's parameters, `$field` taken from the record. The
 * button and the route loader share it, so the loader can hold the screen for the count. */
export function smartButtonSearch(action: ViewAction, record: RecordData) {
  const parameters = Object.fromEntries(
    Object.entries(action.parameters).map(([key, value]) => {
      const field = record[value.slice(1)];
      return [
        key,
        value.startsWith("$")
          ? typeof field === "string" || typeof field === "number"
            ? String(field)
            : ""
          : value,
      ];
    }),
  );
  return { parameters, search: "?" + new URLSearchParams(parameters) };
}
