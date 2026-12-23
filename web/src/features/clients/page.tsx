import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
export const config: ModelConfig = {
  model: "tenancy.Client",
  label: "Clients",
  route: "/clients",
  endpoint: modelRoute("tenancy.client"),
};
export default function Page() {
  return <ModelPage config={config} />;
}
