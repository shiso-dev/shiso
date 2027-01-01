import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { modelRoute } from "../api/model-path";
import type { ListPage } from "./view-types";
import { POLL_OPERATION_MS } from "./limits";
import { refetching } from "./background";
import { useServices } from "./services";

/** The operation that waits or runs on a record, read from the operations so it survives a reload
 * (decision 0127). It polls while there is one; when that one ends, `ended` reads again what its
 * work changed. */
export function useUnderWay<T extends { id: unknown }>(
  queryKey: unknown[],
  params: Record<string, string>,
  pick: (rows: ListPage["results"]) => T | undefined,
  enabled: boolean,
  ended: () => void,
  every: (found: T) => number = () => POLL_OPERATION_MS,
) {
  const services = useServices();
  const found = useQuery({
    queryKey,
    queryFn: async (context) => {
      const page: ListPage = await services.data.read(
        `${modelRoute("operations.operation")}?${new URLSearchParams(params)}`,
        refetching(context),
      );
      return pick(page.results) ?? null;
    },
    enabled,
    refetchInterval: (query) =>
      query.state.data ? every(query.state.data) : false,
  });
  const before = useRef<unknown>(undefined);
  const id = found.data === undefined ? undefined : (found.data?.id ?? null);
  useEffect(() => {
    if (id === undefined) return;
    if (before.current != null && before.current !== id) ended();
    before.current = id;
  });
  return found.data ?? undefined;
}

/** Whether a discovery scan of this server is waiting or running. When it ends, the server's
 * record (its Scan button is allowed again) and, if given, the findings list are read again. */
export function useScanRunning(
  recordEndpoint: string,
  id: string,
  enabled: boolean,
  listEndpoint?: string,
) {
  const { queryClient } = useServices();
  const scan = useUnderWay(
    ["scan-running", id],
    {
      host: id,
      action_type: "host.discover",
      ordering: "-created_at",
      page_size: "1",
    },
    (rows) =>
      ["Queued", "Running"].includes(String(rows[0]?.status))
        ? { id: String(rows[0].id ?? "scan") }
        : undefined,
    enabled,
    () => {
      if (listEndpoint)
        void queryClient.invalidateQueries({
          queryKey: ["list", listEndpoint],
        });
      void queryClient.invalidateQueries({
        queryKey: ["record", recordEndpoint, id],
      });
    },
  );
  return Boolean(scan);
}
