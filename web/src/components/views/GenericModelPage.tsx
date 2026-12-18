import { useQuery } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { useServices } from "../../lib/services";
import { loadViews } from "../../lib/view-data";
import { STALE_SLOW_MS } from "../../lib/limits";
import { ModelPage } from "./ModelPage";
import { RequestState } from "./RequestState";
import { NotFound } from "../NotFound";
import { ApiError } from "../../api/client";

export default function GenericModelPage() {
  const location = useLocation();
  const services = useServices();
  const slug = location.pathname.split("/")[1];
  const query = useQuery({
    queryKey: ["views", slug],
    queryFn: () => loadViews(slug, services.viewCache),
    retry: false,
    staleTime: STALE_SLOW_MS, // view metadata changes only on deploy; prefetch shares this key
  });
  if (
    (query.data && !query.data.resource) ||
    (query.error instanceof ApiError && query.error.status === 404)
  )
    return <NotFound />;
  return query.data?.resource ? (
    <ModelPage config={query.data.resource} />
  ) : (
    <section>
      {query.error && <h1>Not found</h1>}
      <RequestState
        shape={location.pathname.split("/")[2] ? "form" : "list"}
        label="records"
        error={query.error}
        retry={() => void query.refetch()}
      />
    </section>
  );
}
