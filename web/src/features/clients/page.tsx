import { modelRoute } from "../../api/model-path";
import { ModelPage } from "../../components/views/ModelPage";
export default function Page() {
  return (
    <ModelPage
      config={{
        model: "tenancy.Client",
        label: "Clients",
        route: "/clients",
        endpoint: modelRoute("tenancy.client"),
      }}
    />
  );
}
