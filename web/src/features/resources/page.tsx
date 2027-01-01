import { Navigate, useParams } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { NotFound } from "../../components/NotFound";
import { recordQuery } from "../../lib/view-data";
import { modelRoute } from "../../api/model-path";
import { usePointOn } from "../../lib/use-point-on";
import { refused, RequestState } from "../../components/views/RequestState";

/** A resource has no page of its own (decision 0127): its address opens the server workspace
 * with it selected, and the bare list address opens Discovery. */
export default function Page() {
  const { id } = useParams({ strict: false });
  return id ? <Resource id={id} /> : <Navigate to="/discovery" replace />;
}
function Resource({ id }: { id: string }) {
  const resource = useQuery({
    ...recordQuery(modelRoute("discovery.resource"), id),
    retry: false,
  });
  const route = resource.data?.workspace_route as string | null | undefined;
  usePointOn(route);
  if (route === null || refused(resource.error)) return <NotFound />;
  return resource.data ? null : (
    <RequestState
      page
      error={resource.error}
      retry={() => void resource.refetch()}
    />
  );
}
