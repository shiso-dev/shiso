import { reportError } from "./error-routing";
import { useEffect } from "react";
import { useServices } from "./services";
export function useRecentRecord(route: string, id: string, ready: boolean) {
  const services = useServices();
  useEffect(() => {
    if (!ready || !["/projects", "/hosts"].includes(route)) return;
    void services.data
      .write("/api/v1/navigation-entries", "POST", {
        kind: route === "/projects" ? "project" : "host",
        object_id: Number(id),
      })
      .then(() =>
        services.queryClient.invalidateQueries({
          queryKey: ["navigation-entries"],
        }),
      )
      .catch((error) => void reportError(error));
  }, [route, id, ready, services]);
}
