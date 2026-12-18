import { modelRoute } from "../../api/model-path";
import { ModelPage } from "../../components/views/ModelPage";
export default function Page() {
  return (
    <ModelPage
      config={{
        model: "discovery.Candidate",
        endpoint: modelRoute("discovery.candidate"),
        route: "/discovery",
        label: "Discovery",
      }}
    />
  );
}
