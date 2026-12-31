import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
// Registers the Reconcile widget of the operation detail (not needed by any other model).
import "../../components/views/BlockedResources";
// and the server's reason under the steps of a set-up that failed
import "../../components/views/ServerReason";
export const config: ModelConfig = {
  model: "operations.Operation",
  route: "/operations",
  endpoint: modelRoute("operations.operation"),
  label: "Operations",
};
export default function Page() {
  return <ModelPage config={config} />;
}
