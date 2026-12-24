import { useState } from "react";
import styles from "./SeriesChart.module.css";

export interface SeriesPoint {
  at: string;
  value: number | null;
}

const WIDTH = 300;
const HEIGHT = 100;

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

function clock(at: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(at));
}

/** One line chart from zero, drawn in SVG with theme colours only. The heading gives the newest
 * value, or the one under the pointer. A text summary and a table for assistive technology say
 * the same, so the numbers do not depend on the picture. */
export function SeriesChart({
  points,
  label,
  format,
  top: roundTop = (highest) => highest || 1,
}: {
  points: SeriesPoint[];
  label: string;
  /** A value in the words a person reads, with its unit. */
  format: (value: number) => string;
  /** The value the scale ends at, from the highest one. */
  top?: (highest: number) => number;
}) {
  const [pointed, setPointed] = useState<SeriesPoint | null>(null);
  const known = points.filter((p) => p.value !== null);
  if (known.length === 0)
    return (
      <p className={styles.empty}>
        <span className={styles.label}>{label}</span>
        No readings in this time.
      </p>
    );
  const values = known.map((p) => p.value as number);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const top = roundTop(high);
  const first = new Date(points[0]!.at).getTime();
  const span = Math.max(1, new Date(points.at(-1)!.at).getTime() - first);
  const x = (at: string) => ((new Date(at).getTime() - first) / span) * WIDTH;
  const y = (value: number) => HEIGHT - (value / top) * HEIGHT;
  const latest = known.at(-1) as SeriesPoint;
  const shown = pointed && known.includes(pointed) ? pointed : latest;
  const summary = `${label}: lowest ${format(low)}, highest ${format(high)}, latest ${format(latest.value as number)} at ${clock(latest.at)}.`;
  const point = (event: React.PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const at = ((event.clientX - box.left) / box.width) * WIDTH;
    setPointed(
      known.reduce((best, p) =>
        Math.abs(x(p.at) - at) < Math.abs(x(best.at) - at) ? p : best,
      ),
    );
  };
  return (
    <figure className={styles.chart}>
      <figcaption>
        <span className={styles.label}>{label}</span>
        <span className={styles.shown}>
          {shown !== latest && (
            <span className={styles.label}>{clock(shown.at)}</span>
          )}
          {format(shown.value as number)}
        </span>
      </figcaption>
      <div className={styles.frame}>
        <div className={styles.scale} aria-hidden="true">
          <span>{format(top)}</span>
          <span>{format(top / 2)}</span>
          <span>0</span>
        </div>
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={summary}
          className={styles.plot}
          onPointerMove={point}
          onPointerLeave={() => setPointed(null)}
        >
          {[0, HEIGHT / 2, HEIGHT].map((line) => (
            <line
              key={line}
              x1={0}
              x2={WIDTH}
              y1={line}
              y2={line}
              className={styles.grid}
            />
          ))}
          {runs(points).map((run) => {
            const drawn = run.map((p) => `${x(p.at)},${y(p.value as number)}`);
            if (run.length === 1) {
              const [cx, cy] = drawn[0]!.split(",");
              return (
                <circle
                  key={run[0]!.at}
                  cx={cx}
                  cy={cy}
                  r={1.5}
                  className={styles.dot}
                />
              );
            }
            return (
              <g key={run[0]!.at}>
                <polygon
                  points={`${x(run[0]!.at)},${HEIGHT} ${drawn.join(" ")} ${x(run.at(-1)!.at)},${HEIGHT}`}
                  className={styles.area}
                />
                <polyline points={drawn.join(" ")} className={styles.line} />
              </g>
            );
          })}
          {shown !== latest && (
            <line
              x1={x(shown.at)}
              x2={x(shown.at)}
              y1={0}
              y2={HEIGHT}
              className={styles.pointer}
            />
          )}
        </svg>
        <div className={styles.axis} aria-hidden="true">
          <span>{clock(points[0]!.at)}</span>
          <span>{clock(points.at(-1)!.at)}</span>
        </div>
      </div>
      <div className={styles.hidden}>
        <table>
          <caption>{summary}</caption>
          <thead>
            <tr>
              <th>Time</th>
              <th>Value</th>
            </tr>
          </thead>
          <tbody>
            {points.map((p) => (
              <tr key={p.at}>
                <td>{clock(p.at)}</td>
                <td>{p.value === null ? "no reading" : format(p.value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
