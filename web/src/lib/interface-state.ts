import { queryOptions } from "@tanstack/react-query";
import { readJSON } from "../api/client";
import { refetching } from "./background";
import { STALE_FRESH_MS, STALE_SLOW_MS } from "./limits";

export interface InterfacePreferences {
  start_page: "attention" | "projects" | "project";
  start_project: number | null;
  action_views: Record<string, string>;
  theme: "light" | "dark" | "system";
}
export interface NavigationEntry {
  id: number;
  kind: "project" | "host";
  object_id: number;
  label: string;
  route: string;
  pinned: boolean;
}
export const preferencesQuery = queryOptions({
  queryKey: ["interface-preferences"],
  queryFn: (context) =>
    readJSON<InterfacePreferences>(
      "/api/v1/interface-preferences",
      refetching(context),
    ),
  staleTime: STALE_SLOW_MS,
});
export const entriesQuery = queryOptions({
  queryKey: ["navigation-entries"],
  queryFn: (context) =>
    readJSON<{ results: NavigationEntry[] }>(
      "/api/v1/navigation-entries",
      refetching(context),
    ),
  staleTime: STALE_FRESH_MS,
});
