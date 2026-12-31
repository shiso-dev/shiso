import { queryOptions } from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import type { SeriesPoint } from "../../components/ui/SeriesChart";
import { refetching } from "../../lib/background";
import { pollInterval } from "../../lib/services";

/** The time range a Health tab opens with. */
export const DEFAULT_RANGE = "24h";

/** One chart's readings, read again while they are on show. The panel and the page's loader share
 * it, so the charts are there when the page is. */
export function seriesQuery(chart: Record<string, unknown>, range: string) {
  const search = new URLSearchParams({
    subject: String(chart.subject),
    metric: String(chart.metric),
    range,
  });
  return queryOptions({
    queryKey: ["series", chart.subject, chart.metric, range],
    queryFn: (context) =>
      readJSON<{ points: SeriesPoint[] }>(
        `/api/v1/monitoring/series/?${search}`,
        refetching(context),
      ),
    refetchInterval: pollInterval("health"),
    retry: false,
  });
}
