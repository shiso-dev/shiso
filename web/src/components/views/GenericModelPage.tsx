import { usePageLocation } from "../../lib/use-page-location";
import { useQuery } from "@tanstack/react-query";
import { useServices } from "../../lib/services";
import { viewsQuery } from "../../lib/view-data";
import { ModelPage } from "./ModelPage";
import { errorTitle, refused, RequestState } from "./RequestState";
import { NotFound } from "../NotFound";

export default function GenericModelPage() {
  const location = usePageLocation();
  const services = useServices();
  const slug = location.pathname.split("/")[1];
  const query = useQuery(viewsQuery(slug, services.viewCache));
  if ((query.data && !query.data.resource) || refused(query.error))
    return <NotFound />;
  return query.data?.resource ? (
    <ModelPage config={query.data.resource} />
  ) : (
    <section>
      {query.error && <h1>{errorTitle(query.error)}</h1>}
      <RequestState error={query.error} retry={() => void query.refetch()} />
    </section>
  );
}
