import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { useServices } from "../../lib/services";
import { viewsQuery } from "../../lib/view-data";
import { ModelPage } from "./ModelPage";
import { RequestState } from "./RequestState";
import { NotFound } from "../NotFound";
import { ApiError } from "../../api/client";

export default function GenericModelPage() {
  const location = usePageLocation();
  const services = useServices();
  const slug = location.pathname.split("/")[1];
  const query = useQuery(viewsQuery(slug, services.viewCache));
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
      <RequestState error={query.error} retry={() => void query.refetch()} />
    </section>
  );
}
