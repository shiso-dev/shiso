import { modelRoute } from "../../api/model-path";
import { ModelPage } from "../../components/views/ModelPage";
export default function Page() {
  return (
    <ModelPage
      config={{
        model: "tenancy.Project",
        endpoint: modelRoute("tenancy.project"),
        route: "/projects",
        label: "Projects",
      }}
    />
  );
}
