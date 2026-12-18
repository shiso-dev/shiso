import { modelRoute } from "../../api/model-path";
import { ModelPage } from "../../components/views/ModelPage";
export default function Page() {
  return (
    <ModelPage
      config={{
        model: "tenancy.Environment",
        route: "/environments",
        endpoint: modelRoute("tenancy.environment"),
        label: "Environments",
      }}
    />
  );
}
