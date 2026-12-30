import { object } from "../../components/views/Fields";
import { kept } from "../../lib/error-routing";
import { ARRIVAL_WAIT_MS } from "../../lib/limits";
import { arrivalReads } from "../../lib/view-data";
import { DEFAULT_RANGE, seriesQuery } from "./series";

/** The Health panel's code, asked for by the tab that draws it and by the page's loader. */
export const panel = kept(() => import("./HealthPanel"));

// A page that opens on the panel has it when it replaces the last one, and its charts if they
// come in time.
arrivalReads.add("health_panel", (record, client) => {
  const charts = object(record.health).charts;
  const drawn = Promise.all(
    (Array.isArray(charts) ? charts : []).map((chart) =>
      client.prefetchQuery(seriesQuery(object(chart), DEFAULT_RANGE)),
    ),
  );
  const code = Promise.resolve(panel()).catch(() => undefined);
  // code and reads go on after the wait, for the panel to show
  const waited = new Promise((done) => setTimeout(done, ARRIVAL_WAIT_MS));
  return Promise.race([Promise.all([code, drawn]), waited]);
});
