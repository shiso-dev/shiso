import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "../../components/ui/Button";
import { SeriesChart } from "../../components/ui/SeriesChart";
import {
  DialogBody,
  DialogHeader,
  DialogShell,
} from "../../components/views/DialogFrame";
import { ErrorNotice } from "../../components/views/ErrorNotice";
import { Pending } from "../../components/views/KeptHeight";
import { failedBefore } from "../../components/views/RequestState";
import { RecordLink } from "../../components/views/RecordLink";
import {
  fields,
  object,
  Status,
  text,
  Time,
  type FieldProps,
} from "../../components/views/Fields";
import { pollInterval } from "../../lib/services";
import { duration, measure, percent, roundUp, sizeOf } from "../../lib/units";
import { recordQuery } from "../../lib/view-data";
import type { Look, RecordData } from "../../lib/view-types";
import { DEFAULT_RANGE, seriesQuery } from "./series";
import styles from "./HealthPanel.module.css";

const RANGES = ["6h", "24h", "7d", "90d"] as const;
// Said by a tile above, or about the agent itself: nothing a person needs under "More values".
const NOT_LISTED = new Set([
  "host.cpu_permille",
  "host.mem_total_bytes",
  "host.mem_used_bytes",
  "host.disk_total_bytes",
  "host.disk_used_bytes",
  "host.uptime_s",
  "host.agent_queue",
  "host.agent_rss_bytes",
]);

type Data = Record<string, unknown>;
function array(value: unknown): Data[] {
  return Array.isArray(value) ? value.map(object) : [];
}
function day(value: unknown): string {
  return new Date(text(value)).toLocaleDateString("en-GB", {
    dateStyle: "medium",
  });
}
function secondsSince(value: unknown): number {
  return Math.max(0, Date.now() - new Date(text(value)).getTime()) / 1000;
}

/** How long ago in one unit: "12 seconds", "5 minutes", "63 days". */
function age(value: unknown): string {
  const seconds = Math.floor(secondsSince(value));
  const [amount, unit] =
    seconds < 60
      ? [seconds, "second"]
      : seconds < 3600
        ? [Math.floor(seconds / 60), "minute"]
        : seconds < 2 * 86400
          ? [Math.floor(seconds / 3600), "hour"]
          : [Math.floor(seconds / 86400), "day"];
  return `${amount} ${unit}${amount === 1 ? "" : "s"}`;
}

function Chart({ chart, range }: { chart: Data; range: string }) {
  const label = text(chart.label);
  const unit = text(chart.unit);
  const client = useQueryClient();
  const options = seriesQuery(chart, range);
  const query = useQuery({
    ...options,
    retryOnMount: false,
    // the old range stays drawn until the new one is there, unless that one has failed
    placeholderData: (previous) =>
      client.getQueryState(options.queryKey)?.errorUpdateCount
        ? undefined
        : previous,
  });
  return (
    <div
      className={styles.card}
      aria-busy={query.isPending || query.isPlaceholderData}
    >
      {query.data ? (
        <SeriesChart
          points={query.data.points}
          label={label}
          format={(value) => measure(value, unit)}
          top={(highest) => roundUp(highest, unit)}
        />
      ) : query.error || failedBefore(query) ? (
        <ErrorNotice
          error={query.error}
          asking={failedBefore(query)}
          retry={() => query.refetch()}
        >
          Could not load {label}.
        </ErrorNotice>
      ) : (
        <>
          <span className={styles.name}>{label}</span>
          <Pending />
        </>
      )}
    </div>
  );
}

/** The agent's last sign of life. It counts on here: nothing is asked for that. */
function Heartbeat({ agent }: { agent: Data }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => tick((n) => n + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <span className={styles.muted}>
      {agent.connected ? (
        <>
          {text(agent.version) && `Agent ${text(agent.version)}, `}last
          heartbeat {age(agent.last_seen)} ago
        </>
      ) : (
        agent.last_seen != null &&
        `No heartbeat for ${age(agent.last_seen)} (${day(agent.last_seen)})`
      )}
    </span>
  );
}

/** Reads the record the panel shows again each minute, as long as the panel is on show. Health is
 * a field of that record; a form being edited keeps its own values. */
function useFreshRecord(health: unknown) {
  const [, endpoint, id] =
    useQueryClient()
      .getQueryCache()
      .findAll({ queryKey: ["record"] })
      .find(
        (query) =>
          (query.state.data as RecordData | undefined)?.health === health,
      )?.queryKey ?? [];
  useQuery({
    ...recordQuery(text(endpoint), text(id)),
    enabled: Boolean(endpoint),
    refetchInterval: pollInterval("health"),
  });
}

function Tile({ tile }: { tile: Data }) {
  const share = tile.percent as number | undefined;
  const value =
    share === undefined ? duration(secondsSince(tile.since)) : percent(share);
  const detail =
    share === undefined
      ? day(tile.since)
      : tile.total === undefined
        ? ""
        : sizeOf(tile.used as number, tile.total as number);
  return (
    <div className={styles.card} data-tile={text(tile.key)}>
      <dt className={styles.label}>{text(tile.label)}</dt>
      <dd className={styles.value}>{value}</dd>
      <dd className={styles.detail}>{detail}</dd>
      {share !== undefined && (
        <dd
          className={styles.bar}
          data-tone={text(tile.tone) || undefined}
          aria-hidden="true"
        >
          <span style={{ inlineSize: `${Math.min(100, share)}%` }} />
        </dd>
      )}
      {tile.limit !== undefined && (
        <dd className={styles.limit} data-tone={text(tile.tone)}>
          Alert: {text(tile.limit)}
        </dd>
      )}
    </div>
  );
}

/** The log of the server's own agent, for who may read it: the Logs panel in the shared dialog. */
function AgentLog({ record }: { record: RecordData }) {
  const [open, setOpen] = useState(false);
  const logs = object(record.logs);
  const Logs = fields.get("logs_panel");
  if (!Logs || !record.can_view_logs || !text(logs.subject).startsWith("host:"))
    return null;
  return (
    <span className={styles.end}>
      <Button kind="link" onPress={() => setOpen(true)}>
        Agent log
      </Button>
      {open && (
        <DialogShell wide close={() => setOpen(false)}>
          <DialogHeader title="Agent log" close={() => setOpen(false)} />
          <DialogBody>
            <Logs value={logs} node={{} as never} record={record} />
          </DialogBody>
        </DialogShell>
      )}
    </span>
  );
}

function Range({
  range,
  choose,
}: {
  range: string;
  choose: (range: string) => void;
}) {
  return (
    <div role="group" aria-label="Time range" className={styles.ranges}>
      {RANGES.map((span) => (
        <button
          key={span}
          type="button"
          aria-pressed={span === range}
          onClick={() => choose(span)}
        >
          {span}
        </button>
      ))}
    </div>
  );
}

function Tiles({ tiles }: { tiles: Data[] }) {
  if (!tiles.length) return null;
  return (
    <dl className={styles.tiles}>
      {tiles.map((tile) => (
        <Tile key={text(tile.key)} tile={tile} />
      ))}
    </dl>
  );
}

function MoreValues({ tiles, values }: { tiles: Data[]; values: unknown }) {
  const more = array(values).filter(
    (item) => tiles.length > 0 && !NOT_LISTED.has(text(item.key)),
  );
  if (!more.length) return null;
  return (
    <details className={styles.more}>
      <summary>More values</summary>
      <dl>
        {more.map((item) => (
          <div key={text(item.key)}>
            <dt>{text(item.label)}</dt>
            <dd>{measure(Number(item.value), text(item.unit))}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

/** One server of an environment: its name for who may open servers, its one Odoo service where
 * that is known, and its values. */
function Server({ server }: { server: Data }) {
  return (
    <section className={styles.time}>
      <h3 className={styles.heading}>
        Its server
        {text(server.name) && (
          <>
            , <RecordLink to={text(server.href)} label={text(server.name)} />
          </>
        )}
      </h3>
      {text(server.service) && (
        <p className={styles.muted}>Odoo service: {text(server.service)}</p>
      )}
      <Tiles tiles={array(server.tiles)} />
      <MoreValues tiles={array(server.tiles)} values={server.values} />
    </section>
  );
}

/** The Health tab of an environment or a server, all from the one `health` field: the state and
 * the agent, the values of the server a person looks at first, and how they went over time. A
 * server that is not heard from shows what to do instead of old numbers. */
export default function HealthPanel({ value, record }: FieldProps) {
  const [range, setRange] = useState<string>(DEFAULT_RANGE);
  useFreshRecord(value);
  const health = object(value);
  const agent = object(health.agent);
  const layers = array(health.layers);
  const tiles = array(health.tiles);
  const charts = array(health.charts);
  // On an environment the checks and the charts are its own, the values are its server's.
  const environment = layers.length > 0;
  // several servers, each under its own heading; else the one, when there is anything to show
  const several = array(health.servers);
  const servers = several.length
    ? several
    : tiles.length
      ? [{ ...object(health.server), tiles, values: health.values }]
      : [];
  return (
    <div className={styles.panel}>
      <div className={styles.first}>
        <Status value={health.status} look={health.look as Look} />
        <Heartbeat agent={agent} />
        {agent.last_seen != null && <AgentLog record={record} />}
      </div>
      {text(health.advice) && (
        <p className={styles.advice}>{text(health.advice)}</p>
      )}
      {agent.connected === true && layers.length > 0 && (
        <ul className={styles.layers} aria-label="Checks">
          {layers.map((layer) => (
            <li key={text(layer.key)}>
              {text(layer.label)}
              <Status value={layer.state} look={layer.look as Look} />
            </li>
          ))}
          {health.probe_at != null && (
            <li className={styles.muted}>
              Checked <Time value={health.probe_at} />
            </li>
          )}
        </ul>
      )}
      {health.clock_skewed === true && agent.connected === true && (
        <p role="alert" className={styles.advice}>
          The server clock is {duration(Number(health.clock_skew_seconds))} off.
          Readings are stored at the platform's time.
        </p>
      )}
      {!environment && <Tiles tiles={tiles} />}
      {charts.length > 0 && (
        <section className={styles.time}>
          <div className={styles.first}>
            <h3 className={styles.heading}>Over time</h3>
            <span className={styles.end}>
              <Range range={range} choose={setRange} />
            </span>
          </div>
          <div className={styles.charts}>
            {charts.map((chart) => (
              <Chart
                key={`${text(chart.subject)}${text(chart.metric)}`}
                chart={chart}
                range={range}
              />
            ))}
          </div>
        </section>
      )}
      {environment &&
        servers.map((server, index) => <Server key={index} server={server} />)}
      {!environment && <MoreValues tiles={tiles} values={health.values} />}
    </div>
  );
}
