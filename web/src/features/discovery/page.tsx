import { modelRoute } from "../../api/model-path";
import type { ModelConfig } from "../../lib/view-types";
import { ModelPage } from "../../components/views/ModelPage";
export const config: ModelConfig = {
  model: "discovery.Candidate",
  endpoint: modelRoute("discovery.candidate"),
  route: "/discovery",
  label: "Discovery",
};
export default function Page() {
  return <ModelPage config={config} />;
}
