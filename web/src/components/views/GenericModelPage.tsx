import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { useServices } from "../../lib/services";
import { viewsQuery } from "../../lib/view-data";
import { ModelPage } from "./ModelPage";
import { refused, RequestState } from "./RequestState";
import { NotFound } from "../NotFound";

export default function GenericModelPage() {
  const location = usePageLocation();
  const services = useServices();
  const slug = location.pathname.split("/")[1];
  const query = useQuery({
    ...viewsQuery(slug, services.viewCache),
    retryOnMount: false,
  });
  if ((query.data && !query.data.resource) || refused(query.error))
    return <NotFound />;
  return query.data?.resource ? (
    <ModelPage config={query.data.resource} />
  ) : (
    <section>
      <RequestState error={query.error} retry={() => void query.refetch()} />
    </section>
  );
}
