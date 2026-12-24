import { reportError } from "./error-routing";
import { useNavigate } from "@tanstack/react-router";
import type { HistoryState } from "@tanstack/history";
import { useServices } from "./services";

export function useOpenAction() {
  const navigate = useNavigate();
  const services = useServices();
  return (route: string, state: Partial<HistoryState> = {}) => {
    if (!route.startsWith("/") || route.startsWith("//")) return;
    const [path, search = ""] = route.split("?");
    void navigate({
      to: path,
      search: () => Object.fromEntries(new URLSearchParams(search)),
      state: { navigationKind: "menu", pointer: false, ...state },
    });
    const match = /^\/(projects|hosts)\/(\d+)$/.exec(path);
    if (match)
      void services.data
        .write("/api/v1/navigation-entries", "POST", {
          kind: match[1] === "projects" ? "project" : "host",
          object_id: Number(match[2]),
        })
        .then(() =>
          services.queryClient.invalidateQueries({
            queryKey: ["navigation-entries"],
          }),
        )
        .catch((error) => void reportError(error));
  };
}
