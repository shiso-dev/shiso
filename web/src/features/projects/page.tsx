import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
export const config: ModelConfig = {
  model: "tenancy.Project",
  endpoint: modelRoute("tenancy.project"),
  route: "/projects",
  label: "Projects",
};
export default function Page() {
  return <ModelPage config={config} />;
}
