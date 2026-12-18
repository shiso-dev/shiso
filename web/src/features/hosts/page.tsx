import { modelRoute } from "../../api/model-path";
import { ModelPage } from "../../components/views/ModelPage";
export default function Page() {
  return (
    <ModelPage
      config={{
        model: "agents.Host",
        endpoint: modelRoute("agents.host"),
        route: "/hosts",
        label: "Servers",
      }}
    />
  );
}
