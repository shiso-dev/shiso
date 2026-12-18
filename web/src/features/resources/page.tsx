import { useEffect } from "react";
import { Navigate, useNavigate, useParams } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { NotFound } from "../../components/NotFound";
import { RequestState } from "../../components/views/RequestState";
import { recordQuery } from "../../lib/view-data";
import { modelRoute } from "../../api/model-path";

/** A resource has no page of its own (decision 0127): its address opens the server workspace
 * with it selected, and the bare list address opens Discovery. */
export default function Page() {
  const { id } = useParams({ strict: false });
  return id ? <Resource id={id} /> : <Navigate to="/discovery" replace />;
}
function Resource({ id }: { id: string }) {
  const navigate = useNavigate();
  const resource = useQuery({
    ...recordQuery(modelRoute("discovery.resource"), id),
    retry: false,
  });
  const route = resource.data?.workspace_route as string | null | undefined;
  useEffect(() => {
    if (!route) return;
    const [to, query = ""] = route.split("?");
    void navigate({
      to,
      search: () => Object.fromEntries(new URLSearchParams(query)),
      replace: true,
    });
  }, [route]);
  if (route === null || resource.error) return <NotFound />;
  return (
    <RequestState label="resource" retry={() => void resource.refetch()} />
  );
}
