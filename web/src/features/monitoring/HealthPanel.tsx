import { lazy, Suspense, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import {
  fields,
  object,
  Status,
  text,
  Time,
  type FieldProps,
} from "../../components/views/Fields";
import styles from "./HealthPanel.module.css";

// The chart loads when a Health tab opens, not with the first screen (decision 0150).
const SeriesChart = lazy(() => import("../../components/ui/SeriesChart"));

const RANGES = ["6h", "24h", "7d", "90d"] as const;
const STATUS_WORDS: Record<string, string> = {
  healthy: "Healthy",
  service_stopped: "Service stopped",
  odoo_hung: "Odoo hung: running, but not answering",
  business_failed: "Business check failed",
  agent_gone: "Agent gone: no heartbeat",
  unknown: "Not known yet",
};
const LAYER_WORDS: Record<string, string> = {
  ok: "OK",
  failed: "Failing",
  unknown: "Unknown",
  off: "Off",
};

function array(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.map(object) : [];
}

function Chart({
  chart,
  range,
}: {
  chart: Record<string, unknown>;
  range: string;
}) {
  const query = useQuery({
    queryKey: ["series", chart.subject, chart.metric, range],
    queryFn: () =>
      readJSON<{ points: { at: string; value: number | null }[] }>(
        `/api/v1/monitoring/series/?${new URLSearchParams({
          subject: text(chart.subject),
          metric: text(chart.metric),
          range,
        })}`,
      ),
    retry: false,
  });
  if (query.isPending) return <p role="status">Loading the chart…</p>;
  if (!query.data)
    return <p role="alert">Could not load {text(chart.label)}.</p>;
  return (
    <SeriesChart
      points={query.data.points}
      label={text(chart.label)}
      unit={text(chart.unit)}
    />
  );
}

/** The Health tab of an environment or a server: the layers, the agent connection, the server's
 * values and small charts, all from the one `health` field. */
function HealthPanel({ value }: FieldProps) {
  const [range, setRange] = useState<string>("24h");
  const health = object(value);
  const agent = object(health.agent);
  const layers = array(health.layers);
  const values = array(health.values);
  const charts = array(health.charts);
  return (
    <div className={styles.panel}>
      <p className={styles.headline}>
        {STATUS_WORDS[text(health.status)] ?? "Not known yet"}
      </p>
      <dl className={styles.facts}>
        <dt>Agent</dt>
        <dd>
          {agent.connected ? "Connected" : "Not connected"}
          {agent.last_seen ? (
            <>
              {" "}
              · last heartbeat <Time value={agent.last_seen} />
            </>
          ) : null}
        </dd>
        {layers.map((layer) => (
          <div key={text(layer.key)} className={styles.row}>
            <dt>{text(layer.label)}</dt>
            <dd>
              <Status value={LAYER_WORDS[text(layer.state)] ?? ""} />
            </dd>
          </div>
        ))}
        {health.probe_at ? (
          <>
            <dt>Last check</dt>
            <dd>
              <Time value={health.probe_at} />
            </dd>
          </>
        ) : null}
        {health.clock_skewed ? (
          <>
            <dt>Clock</dt>
            <dd role="alert">
              The server clock is {text(health.clock_skew_seconds)} seconds off.
              Readings are stored at the platform's time.
            </dd>
          </>
        ) : null}
      </dl>
      {values.length > 0 && (
        <dl className={styles.facts}>
          {values.map((item) => (
            <div key={text(item.key)} className={styles.row}>
              <dt>{text(item.label)}</dt>
              <dd>
                {text(item.value)} {text(item.unit)}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {charts.length > 0 && (
        <>
          <div role="group" aria-label="Time range" className={styles.ranges}>
            {RANGES.map((span) => (
              <button
                key={span}
                type="button"
                aria-pressed={span === range}
                onClick={() => setRange(span)}
              >
                {span}
              </button>
            ))}
          </div>
          <Suspense fallback={<p role="status">Loading the charts…</p>}>
            {charts.map((chart) => (
              <Chart
                key={`${text(chart.subject)}${text(chart.metric)}`}
                chart={chart}
                range={range}
              />
            ))}
          </Suspense>
        </>
      )}
    </div>
  );
}
fields.add("health_panel", HealthPanel);
