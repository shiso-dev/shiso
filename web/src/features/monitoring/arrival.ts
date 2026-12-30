import { object } from "../../components/views/Fields";
import { kept } from "../../lib/error-routing";
import { arrivalReads } from "../../lib/view-data";
import { DEFAULT_RANGE, seriesQuery } from "./series";

/** The Health panel's code, asked for by the tab that draws it and by the page's loader. */
export const panel = kept(() => import("./HealthPanel"));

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
