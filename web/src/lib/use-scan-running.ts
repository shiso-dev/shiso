import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { modelRoute } from "../api/model-path";
import type { ListPage } from "./view-types";
import { POLL_OPERATION_MS } from "./limits";
import { refetching } from "./background";
import { useServices } from "./services";

/** Whether a discovery scan of this server is waiting or running, read from its operations so it
 * survives a reload (decision 0127). It polls while the scan runs; when the scan ends it refreshes
 * the server's record (its Scan button is allowed again) and, if given, the findings list. */
export function useScanRunning(
  recordEndpoint: string,
  id: string,
  enabled: boolean,
  listEndpoint?: string,
) {
  const services = useServices();
  const scanning = useQuery({
    queryKey: ["scan-running", id],
    queryFn: async (context) => {
      const page: ListPage = await services.data.read(
        `${modelRoute("operations.operation")}?${new URLSearchParams({ host: id, action_type: "host.discover", ordering: "-created_at", page_size: "1" })}`,
        refetching(context),
      );
      return ["Queued", "Running"].includes(String(page.results[0]?.status));
    },
    enabled,
    refetchInterval: (query) => (query.state.data ? POLL_OPERATION_MS : false),
  });
  const wasScanning = useRef(false);
  useEffect(() => {
    if (wasScanning.current && scanning.data === false) {
      if (listEndpoint)
        void services.queryClient.invalidateQueries({
          queryKey: ["list", listEndpoint],
        });
      void services.queryClient.invalidateQueries({
        queryKey: ["record", recordEndpoint, id],
      });
    }
    wasScanning.current = Boolean(scanning.data);
  }, [scanning.data, id, recordEndpoint, listEndpoint, services.queryClient]);
  return Boolean(scanning.data);
}
