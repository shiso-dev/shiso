import { Suspense, useRef } from "react";
import { Skeleton } from "../views/Skeleton";
import { useLocation } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { clientActions } from "./registry";
import { useServices } from "../../lib/services";
import { NotFound } from "../NotFound";
import { RequestState } from "../views/RequestState";
import { useFoldedTitle } from "../PageFrame";

export default function ClientActionPage() {
  const services = useServices();
  const location = useLocation();
  const found = services.navigation.apps
    .flatMap((app) => app.items)
    .find(
      (item) =>
        item.route === location.pathname && item.action?.type === "client",
    );
  // While the page is leaving for another route, the page being left keeps drawing.
  const last = useRef(found);
  if (found) last.current = found;
  const item = found ?? last.current;
  const tag = item?.action?.tag;
  // A client page's name is its one-row title, never repeated beneath it (decision 0122).
  useFoldedTitle(item?.label ?? null);
  const allowed = useQuery({
    queryKey: ["client-action", tag, item?.route],
    queryFn: () =>
      services.data.read<{
        type: string;
        tag: string;
        parameters: Record<string, string>;
      }>(
        `/api/v1/client-actions/${encodeURIComponent(tag!)}?${new URLSearchParams({ route: item!.route })}`,
      ),
    enabled: Boolean(tag && clientActions.get(tag)),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const Component =
    tag &&
    allowed.isSuccess &&
    !allowed.isFetching &&
    allowed.isFetchedAfterMount &&
    allowed.data?.tag === tag
      ? clientActions.get(tag)
      : undefined;
  if (!tag || !clientActions.get(tag)) return <NotFound />;
  const shape = tag === "attention" ? "attention" : "form";
  if (!Component)
    return (
      <RequestState
        label={item?.label ?? "page"}
        shape={shape}
        error={allowed.error}
        retry={() => void allowed.refetch()}
      />
    );
  return (
    <Suspense fallback={<Skeleton shape={shape} />}>
      <Component parameters={allowed.data!.parameters} />
    </Suspense>
  );
}
