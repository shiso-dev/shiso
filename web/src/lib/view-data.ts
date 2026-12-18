import { queryOptions } from "@tanstack/react-query";
import { readJSON } from "../api/client";
import { refetching } from "./background";
import type { GroupPage, ListPage, ViewMetadata } from "./view-types";
import { STALE_FRESH_MS, STALE_SLOW_MS } from "./limits";
import { recordPath } from "../api/model-path";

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
    queryFn: () => readJSON<GroupPage>(`${endpoint}?${params}`),
    staleTime: STALE_FRESH_MS,
  });
}

export function listQuery(endpoint: string, search = "") {
  return queryOptions({
    queryKey: ["list", endpoint, search],
    queryFn: (context) =>
      readJSON<ListPage>(endpoint + search, refetching(context)),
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
  params.set("start", String(Math.max(0, start)));
  return { route, search: Object.fromEntries(params) };
}
