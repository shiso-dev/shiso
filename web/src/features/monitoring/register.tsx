import { lazy, Suspense } from "react";
import { fields } from "../../components/views/Fields";
import { later } from "../../lib/error-routing";

// The panel and its charts load with the first Health tab, not with the first screen.
const HealthPanel = lazy(later(() => import("./HealthPanel")));

fields.add("health_panel", (props) => (
  <Suspense fallback={null}>
    <HealthPanel {...props} />
  </Suspense>
));
