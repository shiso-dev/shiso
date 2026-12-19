import styles from "./SeriesChart.module.css";

export interface SeriesPoint {
  at: string;
  value: number | null;
}

const WIDTH = 300;
const HEIGHT = 80;

/** The runs of points that have a value: a gap (no value) ends a run, so the line breaks there
 * and a missing minute is never drawn as zero. */
function runs(points: SeriesPoint[]): SeriesPoint[][] {
  const found: SeriesPoint[][] = [];
  for (const point of points) {
    if (point.value === null) found.push([]);
    else if (found.length === 0 || found[found.length - 1] === undefined)
      found.push([point]);
    else found[found.length - 1]!.push(point);
  }
  return found.filter((run) => run.length > 0);
}

function clock(at: string, locale?: string): string {
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "short",
    timeStyle: "short",
  }).format(new Date(at));
}

/** One small line chart, drawn in SVG with theme colours only. It has a text summary and a table
 * for assistive technology, so the numbers do not depend on the picture. */
export function SeriesChart({
  points,
  label,
  unit,
}: {
  points: SeriesPoint[];
  label: string;
  unit: string;
}) {
  const known = points.filter((p) => p.value !== null);
  if (known.length === 0)
    return <p className={styles.empty}>{label}: no readings in this range.</p>;
  const values = known.map((p) => p.value as number);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const times = points.map((p) => new Date(p.at).getTime());
  const first = times[0] as number;
  const span = Math.max(1, (times[times.length - 1] as number) - first);
  const x = (at: string) => ((new Date(at).getTime() - first) / span) * WIDTH;
  const y = (value: number) =>
    HEIGHT -
    (high === low ? HEIGHT / 2 : ((value - low) / (high - low)) * HEIGHT);
  const latest = known[known.length - 1] as SeriesPoint;
  const summary = `${label}: lowest ${low} ${unit}, highest ${high} ${unit}, latest ${latest.value} ${unit} at ${clock(latest.at)}.`;
  return (
    <figure className={styles.chart}>
      <figcaption>
        {label}{" "}
        <span className={styles.latest}>
          {latest.value} {unit}
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={summary}
        className={styles.plot}
      >
        {runs(points).map((run) =>
          run.length === 1 ? (
            <circle
              key={run[0]!.at}
              cx={x(run[0]!.at)}
              cy={y(run[0]!.value as number)}
              r={1.5}
              className={styles.dot}
            />
          ) : (
            <polyline
              key={run[0]!.at}
              points={run
                .map((p) => `${x(p.at)},${y(p.value as number)}`)
                .join(" ")}
              className={styles.line}
            />
          ),
        )}
      </svg>
      <div className={styles.axis} aria-hidden="true">
        <span>{clock(points[0]!.at)}</span>
        <span>{clock(points[points.length - 1]!.at)}</span>
      </div>
      <table className={styles.hidden}>
        <caption>{summary}</caption>
        <thead>
          <tr>
            <th>Time</th>
            <th>{unit || "Value"}</th>
          </tr>
        </thead>
        <tbody>
          {points.map((p) => (
            <tr key={p.at}>
              <td>{clock(p.at)}</td>
              <td>{p.value === null ? "no reading" : p.value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}

export default SeriesChart;
