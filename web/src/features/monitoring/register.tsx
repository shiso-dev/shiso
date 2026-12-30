import { lazy, Suspense } from "react";
import { fields, object } from "../../components/views/Fields";
import { Pending } from "../../components/views/KeptHeight";
import { kept, later } from "../../lib/error-routing";
import { arrivalReads } from "../../lib/view-data";
import { DEFAULT_RANGE, seriesQuery } from "./series";

// The panel and its charts load with the first Health tab, not with the first screen.
const panel = kept(() => import("./HealthPanel"));
const HealthPanel = lazy(later(panel));

fields.add("health_panel", (props) => (
  <Suspense fallback={<Pending />}>
    <HealthPanel {...props} />
  </Suspense>
));

// A page that opens on the panel has it, charts and all, when it replaces the last one.
arrivalReads.add("health_panel", (record, client) => {
  const charts = object(record.health).charts;
  return Promise.all([
    Promise.resolve(panel()).catch(() => undefined),
    ...(Array.isArray(charts) ? charts : []).map((chart) =>
      client.prefetchQuery(seriesQuery(object(chart), DEFAULT_RANGE)),
    ),
  ]);
});
