import { lazy, Suspense } from "react";
import { fields } from "../../components/views/Fields";
import { Pending } from "../../components/views/KeptHeight";
import views from "../../components/views/Views.module.css";
import { later } from "../../lib/error-routing";
import { panel } from "./arrival";

// The panel and its charts load with the first Health tab, not with the first screen.
const HealthPanel = lazy(later(panel));

fields.add("health_panel", (props) =>
  props.value == null ? (
    <p className={views.muted}>No health yet.</p>
  ) : (
    <Suspense fallback={<Pending />}>
      <HealthPanel {...props} />
    </Suspense>
  ),
);
