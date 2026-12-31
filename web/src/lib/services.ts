import { createContext, useContext } from "react";
import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { ApiError, createApiClient, readJSON, writeJSON } from "../api/client";
import { notify } from "./notifications";
import { reportError } from "./error-routing";
import type { StartData } from "../api/start-data";
import type { ViewMetadata } from "./view-types";
import {
  POLL_HEALTH_MS,
  POLL_OPERATION_MS,
  POLL_OVERVIEW_MS,
  STALE_FRESH_MS,
} from "./limits";

export function createServices(startData: StartData) {
  return {
    startData,
    navigation: startData.navigation,
    api: createApiClient(startData.csrf_token),
    data: {
      read: readJSON,
      write: <T>(
        path: string,
        method: "POST" | "PUT" | "PATCH" | "DELETE",
        body?: unknown,
        key?: string,
      ) => writeJSON<T>(path, method, startData.csrf_token, body, key),
    },
    notifications: { notify },
    viewCache: new Map<string, ViewMetadata>(),
    queryClient: new QueryClient({
      // A query's own block shows its refusal (RequestState); a mutation nobody caught goes
      // through the one door. Only a bug in the page itself opens the dialog for a query.
      queryCache: new QueryCache({
        onError: (error) => void reportError(error, { query: true }),
      }),
      mutationCache: new MutationCache({
        onError: (error, _variables, _context, mutation) => {
          if (!mutation.meta?.saysItsOwn)
            void reportError(error, { fields: false });
        },
      }),
      defaultOptions: {
        queries: {
          // The one freshness rule (U5r3a): data shown a moment ago is reused for STALE_FRESH_MS,
          // then refetched when the window regains focus, so a tab left open never shows old data
          // after the person comes back. A query that needs another freshness says so itself, with
          // a reason (a deploy-only value, a poll, a permission check).
          staleTime: STALE_FRESH_MS,
          refetchOnWindowFocus: true,
          // A refusal (4xx) is the answer; a lost connection or a server fault is tried once more.
          retry: (count, error) =>
            count < 1 && !(error instanceof ApiError && error.status < 500),
          refetchInterval: false,
          refetchIntervalInBackground: false,
        },
      },
    }),
  };
}
export type Services = ReturnType<typeof createServices>;
export const ServicesContext = createContext<Services | null>(null);
export function useServices() {
  const services = useContext(ServicesContext);
  if (!services) throw new Error("SHISO services are missing.");
  return services;
}

/** The states an operation can still leave by itself. */
export const UNDER_WAY = [
  "requested",
  "planning",
  "waiting_for_approval",
  "queued",
  "running",
  "canceling",
  "verifying",
];

/** How often to ask again; `false` is not at all. A tab at the back asks nothing: react-query holds
 * the timer there (`refetchIntervalInBackground`). Asking the document here would stop it for good
 * when the data arrives in a tab that is not looked at. */
export function pollInterval(
  page: "overview" | "operation" | "health" | "other",
  state?: string,
  visible = true,
): number | false {
  if (!visible) return false;
  if (page === "overview") return POLL_OVERVIEW_MS;
  if (page === "health") return POLL_HEALTH_MS;
  return page === "operation" && UNDER_WAY.includes(state ?? "")
    ? POLL_OPERATION_MS
    : false;
}
