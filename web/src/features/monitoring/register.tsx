import { lazy, Suspense } from "react";
import { fields } from "../../components/views/Fields";
import { Pending } from "../../components/views/KeptHeight";
import { later } from "../../lib/error-routing";
import { panel } from "./arrival";

// The panel and its charts load with the first Health tab, not with the first screen.
const HealthPanel = lazy(later(panel));

fields.add("health_panel", (props) => (
  <Suspense fallback={<Pending />}>
    <HealthPanel {...props} />
  </Suspense>
));
