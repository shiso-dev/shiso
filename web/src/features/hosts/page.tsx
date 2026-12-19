import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
export const config: ModelConfig = {
  model: "agents.Host",
  endpoint: modelRoute("agents.host"),
  route: "/hosts",
  label: "Servers",
};
export default function Page() {
  return <ModelPage config={config} />;
}
