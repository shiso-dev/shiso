import { modelRoute } from "../../api/model-path";
import { ModelPage } from "../../components/views/ModelPage";
// Registers the Reconcile widget of the operation detail (not needed by any other model).
import "../../components/views/BlockedResources";
export default function Page() {
  return (
    <ModelPage
      config={{
        model: "operations.Operation",
        route: "/operations",
        endpoint: modelRoute("operations.operation"),
        label: "Operations",
      }}
    />
  );
}
