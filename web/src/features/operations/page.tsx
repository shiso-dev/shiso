import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
// Registers the Reconcile widget of the operation detail (not needed by any other model).
import "../../components/views/BlockedResources";
export const config: ModelConfig = {
  model: "operations.Operation",
  route: "/operations",
  endpoint: modelRoute("operations.operation"),
  label: "Operations",
};
export default function Page() {
  return <ModelPage config={config} />;
}
