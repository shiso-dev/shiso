import type { ComponentType } from "react";
import { registry } from "../../lib/registry";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { KIND_ICONS, STAGE_ICONS } from "../../lib/icon-names";
import { Icon } from "./Icon";
import layout from "./MobileRows.module.css";
import styles from "./Views.module.css";
import { RecordLink } from "./RecordLink";
import {
  MINUTES_PER_DAY,
  MINUTES_PER_HOUR,
  MS_PER_MINUTE,
} from "../../lib/limits";

export interface FieldProps {
  value: unknown;
  node: ViewNode;
  record: RecordData;
  detail?: boolean;
}
export const fields = registry.category<ComponentType<FieldProps>>("fields");
export const view_widgets =
  registry.category<ComponentType<{ node: ViewNode; record: RecordData }>>(
    "view_widgets",
  );
export const views =
  registry.category<ComponentType<{ metadata: unknown; record: RecordData }>>(
    "views",
  );

export function object(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}
export function text(value: unknown): string {
  return typeof value === "string" || typeof value === "number"
    ? String(value)
    : "";
}
export function Time({ value, detail }: Pick<FieldProps, "value" | "detail">) {
  const date = new Date(text(value));
  if (!Number.isFinite(date.getTime())) return <span>Not checked yet</span>;
  const minutes = Math.max(
    0,
    Math.floor((Date.now() - date.getTime()) / MS_PER_MINUTE),
  );
  const age =
    minutes < 1
      ? "Just now"
      : minutes < MINUTES_PER_HOUR
        ? `${minutes} min ago`
        : minutes < MINUTES_PER_DAY
          ? `${Math.floor(minutes / MINUTES_PER_HOUR)} h ago`
          : `${Math.floor(minutes / MINUTES_PER_DAY)} ${minutes < 2 * MINUTES_PER_DAY ? "day" : "days"} ago`;
  const exact = date.toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
  });
  return (
    <time dateTime={date.toISOString()} title={exact} tabIndex={0}>
      {age}
      {detail && <span className={styles.muted}> ({exact})</span>}
    </time>
  );
}
const status: Record<string, [string, string]> = {
  Succeeded: ["success", "check"],
  Failed: ["danger", "cross"],
  Rejected: ["danger", "cross"],
  Running: ["info", "running"],
  "Waiting for approval": ["warning", "clock"],
  "Needs attention": ["warning", "warning"],
  Queued: ["neutral", "clock"],
  Pending: ["neutral", "clock"],
  Enrolled: ["success", "check"],
  Active: ["success", "check"],
  Inactive: ["neutral", "cross"],
  Invited: ["warning", "clock"],
  "Not invited": ["neutral", "clock"],
  Revoked: ["danger", "cross"],
  Installed: ["success", "check"],
  "To install": ["warning", "clock"],
  "To uninstall": ["warning", "clock"],
  Adopted: ["success", "check"],
  Candidate: ["neutral", "clock"],
  Gone: ["neutral", "cross"],
  Cancelled: ["neutral", "cross"],
  "Own Odoo service": ["success", "check"],
  "Own PostgreSQL server": ["success", "check"],
  "Needs separation": ["danger", "cross"],
  "Same project and host, not approved": ["warning", "warning"],
  "Not known yet": ["neutral", "unknown"],
  OK: ["success", "check"],
  Failing: ["danger", "cross"],
  Unknown: ["neutral", "unknown"],
  Off: ["neutral", "cross"],
};
export function Status({ value }: Pick<FieldProps, "value">) {
  const word = text(value);
  const [tone, icon] = status[word] ?? ["neutral", "unknown"];
  return (
    <span className={styles.status} data-tone={tone}>
      <Icon name={icon} />
      {word}
    </span>
  );
}
function Observed({ value }: FieldProps) {
  const data = object(value);
  const tones: Record<string, [string, string, string]> = {
    fresh: ["Up to date", "success", "check"],
    stale: ["Out of date", "warning", "clock"],
    offline: ["Offline", "danger", "cross"],
    unknown: ["Not checked yet", "neutral", "unknown"],
  };
  const [word, tone, icon] = tones[text(data.freshness)] ?? tones.unknown;
  return (
    <span className={styles.observed} data-tone={tone}>
      <Icon name={icon} />
      {word}
      {data.observed_at != null && (
        <span className={styles.muted}>
          {" "}
          · <Time value={data.observed_at} />
        </span>
      )}
      {data.complete === false && data.freshness !== "unknown" && (
        <span className={styles.muted}> · Incomplete check</span>
      )}
    </span>
  );
}
export function EnvironmentType({ value }: Pick<FieldProps, "value">) {
  const kind = text(value);
  return (
    <span className={styles.chip} data-kind={kind}>
      {(STAGE_ICONS as Record<string, string>)[kind] && (
        <Icon name={(STAGE_ICONS as Record<string, string>)[kind]} />
      )}
      {kind ? kind[0].toUpperCase() + kind.slice(1) : "Not specified"}
    </span>
  );
}
/** Where a link target opens. An environment or a resource opens inside the workspace of the
 * project or server that holds it, when the target says which. */
function targetHref(data: Record<string, unknown>) {
  const id = text(data.id);
  const type = text(data.type);
  if (type === "environment" && data.project != null)
    return `/projects/${text(data.project)}?view=workspace&child=${id}`;
  if (type === "resource" && data.host != null)
    return `/hosts/${text(data.host)}?view=workspace&child=${id}`;
  const route = {
    environment: "/environments",
    project: "/projects",
    client: "/clients",
    host: "/hosts",
  }[type];
  return route && `${route}/${id}`;
}
function Reference({ value, node, record }: FieldProps) {
  if (Array.isArray(value))
    return (
      <span>
        {value.map((target, index) => {
          const data = object(target);
          const href = targetHref(data);
          return (
            <span key={index}>
              {index > 0 && ", "}
              {data.name && href ? (
                <RecordLink to={href} label={text(data.name)} />
              ) : (
                "Target"
              )}
              {data.production === true && (
                <>
                  {" "}
                  <EnvironmentType value="production" />
                </>
              )}
            </span>
          );
        })}
      </span>
    );
  const id = record[node.reference_id ?? ""];
  const label = node.display_field ? record[node.display_field] : value;
  return node.route && id != null ? (
    <RecordLink to={`${node.route}/${text(id)}`} label={text(label)} />
  ) : (
    <span>{text(label)}</span>
  );
}
function Person({ value }: FieldProps) {
  return <span>{text(object(value).display_name)}</span>;
}
function Timeline({ value, detail }: FieldProps) {
  if (!Array.isArray(value) || value.length === 0)
    return <p className={styles.muted}>No events yet.</p>;
  return (
    <ol className={styles.timeline}>
      {value.map((item, index) => {
        const row = object(item);
        const time = row.issued_at ?? row.approved_at ?? row.created_at;
        return (
          <li key={index}>
            <Time value={time} detail={detail} />
            <div>
              <strong>
                {row.plan_revision != null
                  ? `Revision ${text(row.plan_revision)} approved`
                  : text(row.type) || "Event"}
              </strong>
              {row.approver_display_name != null && (
                <> by {text(row.approver_display_name)}</>
              )}
              {row.state != null && <p>{text(row.state)}</p>}
              {row.attention_reason != null && (
                <p>{text(row.attention_reason)}</p>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
fields.add("text", ({ value }) => <span>{text(value)}</span>);
fields.add("number", ({ value }) => (
  <span className={styles.number}>{text(value)}</span>
));
fields.add("status", Status);
fields.add("kind", ({ value, record }) => {
  const icon = (KIND_ICONS as Record<string, string>)[text(record.kind)];
  return (
    <span className={styles.kind}>
      {icon && <Icon name={icon} />}
      {text(value)}
    </span>
  );
});
fields.add("observed", Observed);
fields.add("environment_type", EnvironmentType);
fields.add("reference", Reference);
fields.add("time", Time);
fields.add("person", Person);
fields.add("timeline", Timeline);
fields.add("mono", ({ value }) => <code>{text(value)}</code>);
fields.add("json", ({ value }) => (
  <pre className={styles.json}>{JSON.stringify(value, null, 2)}</pre>
));
fields.add("line_table", ({ value, node }) => (
  <div
    className={`${styles.frame} ${layout.stacked}`}
    role="region"
    aria-label={node.label}
    tabIndex={0}
  >
    <table className={`${styles.table} ${styles.lineTable}`}>
      <caption>{node.label}</caption>
      <thead>
        <tr>
          {node.columns?.map((column) => (
            <th key={column.name} scope="col">
              {column.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {Array.isArray(value) &&
          value.map((row, index) => (
            <tr key={index}>
              {node.columns?.map((column) => (
                <td
                  key={column.name}
                  data-empty={
                    text(object(row)[column.name]) === "" || undefined
                  }
                >
                  <span className="phone-label">{column.label}</span>
                  {text(object(row)[column.name])}
                </td>
              ))}
            </tr>
          ))}
      </tbody>
    </table>
  </div>
));

export function FieldValue(props: Omit<FieldProps, "value">) {
  const stored = props.record[props.node.field ?? ""];
  if (stored === undefined || stored === null) return null;
  // A list of words (the secrets stored) reads as one line.
  if (
    (props.node.widget ?? "text") === "text" &&
    Array.isArray(stored) &&
    stored.every((item) => typeof item === "string")
  )
    return <span>{stored.join(", ")}</span>;
  // A yes or no is a ticked or empty box, read-only: a list cell and a form in read mode both show it.
  if (typeof stored === "boolean" && (props.node.widget ?? "text") === "text")
    return (
      <input
        type="checkbox"
        checked={stored}
        disabled
        aria-label={stored ? "Yes" : "No"}
      />
    );
  // A choice is read as its label ("Assigned only"), not its stored value ("assigned").
  const value =
    (props.node.widget ?? "text") === "text"
      ? (props.node.input?.choices?.find((choice) => choice.value === stored)
          ?.label ?? stored)
      : stored;
  const Widget = fields.get(props.node.widget ?? "text");
  return Widget ? <Widget {...props} value={value} /> : null;
}
