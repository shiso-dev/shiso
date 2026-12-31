import { useQuery } from "@tanstack/react-query";
import { clientActions } from "./registry";
import { useServices } from "../../lib/services";
import { usePageLocation } from "../../lib/use-page-location";
import { NotFound } from "../NotFound";
import { RequestState } from "../views/RequestState";
import { useFoldedTitle } from "../PageFrame";
import { clientActionQuery, clientModuleQuery } from "../../lib/view-data";

export default function ClientActionPage() {
  const services = useServices();
  const location = usePageLocation();
  const item = services.navigation.apps
    .flatMap((app) => app.items)
    .find(
      (item) =>
        item.route === location.pathname && item.action?.type === "client",
    );
  const tag = item?.action?.tag;
  // A client page's name is its one-row title, never repeated beneath it (decision 0122).
  useFoldedTitle(item?.label ?? null);
  const registered = Boolean(tag && clientActions.get(tag));
  const allowed = useQuery({
    ...clientActionQuery(services, tag ?? "", item?.route ?? ""),
    enabled: registered,
    // The loader already tried the check; a refusal is shown, not read again on mount.
    retryOnMount: false,
  });
  // A refetch keeps the allowed page drawn: blanking it while the check is read again is what 0175 forbids.
  const permitted = allowed.isSuccess && allowed.data?.tag === tag;
  // The route loader ensures the module once the check allows it; this covers a retry after a refusal.
  const module = useQuery({
    ...clientModuleQuery(tag ?? ""),
    enabled: registered && permitted,
  });
  const Component = permitted ? module.data?.default : undefined;
  if (!registered) return <NotFound />;
  if (!Component)
    return (
      <RequestState
        page
        error={allowed.error}
        retry={() => void allowed.refetch()}
      />
    );
  return <Component parameters={allowed.data!.parameters} />;
}
