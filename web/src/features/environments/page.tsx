import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
export const config: ModelConfig = {
  model: "tenancy.Environment",
  route: "/environments",
  endpoint: modelRoute("tenancy.environment"),
  label: "Environments",
};
export default function Page() {
  return <ModelPage config={config} />;
}
