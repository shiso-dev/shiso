import type { ComponentType, CSSProperties } from "react";
import { registry } from "../../lib/registry";
import type { Look, RecordData, ViewNode } from "../../lib/view-types";
import { KIND_ICONS, STAGE_ICONS } from "../../lib/icon-names";
import { Icon } from "./Icon";
import layout from "./MobileRows.module.css";
import { exactTime } from "../../lib/local-time";
import styles from "./Views.module.css";
import { RecordLink } from "./RecordLink";
import { LabelUnit } from "./FieldInput";
import shell from "../Shell.module.css";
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
  /** For a table of lines this person may add to: the reading page's Add button starts Edit. */
  add?: () => void;
}
/** The field whose table adds a line as soon as it is edited: its Add was pressed while reading. */
export const askedLine = { field: "" };
/** The last line of a table of lines somebody may edit: the same when read and when edited, with
 * no line yet beside "No people yet.", so nothing below moves (decision 0223). */
export function AddRow({
  id,
  span,
  label,
  singular = "row",
  none,
  disabled,
  onAdd,
}: {
  id?: string;
  span: number;
  label: string;
  singular?: string;
  none: boolean;
  disabled?: boolean;
  onAdd: () => void;
}) {
  return (
    <tr data-add>
      <td colSpan={span}>
        {none && (
          <span className={styles.muted}>No {label.toLowerCase()} yet.</span>
        )}
        <button
          id={id}
          type="button"
          className={styles.button}
          disabled={disabled}
          onClick={onAdd}
        >
          Add {singular}
        </button>
      </td>
    </tr>
  );
}
export const fields = registry.category<ComponentType<FieldProps>>("fields");
export const view_widgets =
  registry.category<
    ComponentType<{ node: ViewNode; record: RecordData; model?: string }>
  >("view_widgets");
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
/** How long ago a moment was, or how long until it. */
export function age(date: Date) {
  const past = Date.now() - date.getTime();
  // Round away the seconds since the value was made: "in 2 h", not "in 119 min".
  const minutes =
    past >= 0
      ? Math.floor(past / MS_PER_MINUTE)
      : Math.round(-past / MS_PER_MINUTE);
  const span =
    minutes < MINUTES_PER_HOUR
      ? `${minutes} min`
      : minutes < MINUTES_PER_DAY
        ? `${Math.floor(minutes / MINUTES_PER_HOUR)} h`
        : `${Math.floor(minutes / MINUTES_PER_DAY)} ${minutes < 2 * MINUTES_PER_DAY ? "day" : "days"}`;
  return minutes < 1 ? "Just now" : past < 0 ? `in ${span}` : `${span} ago`;
}
export function Time({ value, detail }: Pick<FieldProps, "value" | "detail">) {
  const date = new Date(text(value));
  // on New a view may say what stands there before the first time
  if (!Number.isFinite(date.getTime()))
    return (
      <span>
        {typeof value === "string" && value ? value : "Not checked yet"}
      </span>
    );
  const exact = exactTime(date);
  return (
    <time dateTime={date.toISOString()} title={exact} tabIndex={0}>
      {age(date)}
      {detail && <span className={styles.muted}> ({exact})</span>}
    </time>
  );
}
/** One status as the server describes it; a value without a look reads as itself, grey. */
export function Status({
  value,
  look,
}: {
  value: unknown;
  look: Look | null | undefined;
}) {
  return (
    <span className={styles.status} data-tone={look?.tone ?? "neutral"}>
      <Icon name={look?.icon ?? "unknown"} />
      <span>{look?.label ?? text(value)}</span>
    </span>
  );
}
/** The second value of a card: with its widget, or as its plain word, never in a colour. */
export function CardTag({
  card,
  row,
}: {
  card: {
    tag?: string;
    tag_widget?: string;
    looks?: Record<string, Look>;
  };
  row: RecordData;
}) {
  if (!card.tag || !row[card.tag]) return null;
  const value = row[card.tag];
  const Widget = card.tag_widget ? fields.get(card.tag_widget) : undefined;
  return Widget ? (
    <Widget value={value} record={row} node={{} as ViewNode} />
  ) : (
    <span className={styles.muted}>
      {card.looks?.[text(value)]?.label ?? text(value)}
    </span>
  );
}
function Observed({ value, node }: FieldProps) {
  const data = object(value);
  const freshness = text(data.freshness) || "unknown";
  const look = node.looks?.[freshness];
  const line = (
    <span className={styles.observed} data-tone={look?.tone ?? "neutral"}>
      <Icon name={look?.icon ?? "unknown"} />
      <span>{text(data.label) || (look?.label ?? freshness)}</span>
      {data.observed_at != null && (
        <span className={styles.muted}>
          {" "}
          · <Time value={data.observed_at} />
        </span>
      )}
      {data.complete === false && freshness !== "unknown" && (
        <span className={styles.muted}> · Incomplete check</span>
      )}
    </span>
  );
  if (data.note == null) return line;
  return (
    <div>
      {line}
      <div className={styles.muted}>{text(data.note)}</div>
    </div>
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
/** Before the name of something in production: a small sign, never a badge, because the name often
 * says the word itself, and need not. */
export function ProductionSign() {
  return (
    <span className={styles.productionSign} title="Production">
      <Icon name={STAGE_ICONS.production} />
      <span className={styles.sr}>Production</span>
    </span>
  );
}
/** Where a link target opens. An environment or a resource opens inside the workspace of the
 * project or server that holds it, when the target says which. */
export function targetHref(data: Record<string, unknown>) {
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
          const href = text(data.href) || targetHref(data);
          return (
            <span key={index}>
              {index > 0 && ", "}
              {data.production === true && <ProductionSign />}
              {data.name && href ? (
                <RecordLink to={href} label={text(data.name)} />
              ) : (
                text(data.name) || "Target"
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
/** What became of an approval that does not count. A finished operation's approvals stop counting
 * by time alone, so without a stored reason only one that still waits says it. */
function lapsed(row: Record<string, unknown>, state: unknown) {
  if (row.valid !== false) return "";
  if (row.invalidation_reason === "expired") return "ran out";
  if (row.invalidated_at) return "no longer counts";
  if (state !== "queued" && state !== "waiting_for_approval") return "";
  return Date.parse(text(row.expires_at)) <= Date.now()
    ? "ran out"
    : "no longer counts";
}
const ENDED = new Set(["succeeded", "failed", "canceled", "rejected"]);
function Timeline({ value, node, detail, record }: FieldProps) {
  if (!Array.isArray(value) || value.length === 0)
    return <p className={styles.muted}>No {node.label.toLowerCase()} yet.</p>;
  return (
    <ol className={styles.timeline}>
      {value.map((item, index) => {
        const row = object(item);
        const time = row.issued_at ?? row.approved_at ?? row.created_at;
        return (
          <li key={index}>
            {/* a step nothing has begun yet has no time to read */}
            {time ? (
              <Time value={time} detail={detail} />
            ) : (
              // empty once the operation has ended: the step never will start
              <span>
                {ENDED.has(text(record.state)) ? "" : "Not started yet"}
              </span>
            )}
            <div>
              <strong>
                {row.plan_revision != null
                  ? `Revision ${text(row.plan_revision)} approved`
                  : text(row.title) || text(row.type) || "Event"}
              </strong>
              {row.approver_display_name != null && (
                <> by {text(row.approver_display_name)}</>
              )}
              {lapsed(row, record.state) && (
                <p>It {lapsed(row, record.state)}.</p>
              )}
              {row.state != null && (
                <p>
                  <Status
                    value={row.state}
                    look={row.status_look as Look | undefined}
                  />
                </p>
              )}
              {["service", "message", "note"].map(
                (key) => Boolean(row[key]) && <p key={key}>{text(row[key])}</p>,
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
fields.add("text", ({ value }) => <span>{text(value)}</span>);
fields.add("number", ({ value, node, record }) => {
  const number = <span className={styles.number}>{text(value)}</span>;
  if (!node.tab || !value) return number;
  const href = `${node.route}/${text(record[node.reference_id!])}#tab=${node.tab}`;
  return (
    <RecordLink to={href} label={text(record.name)}>
      {number}
    </RecordLink>
  );
});
fields.add("status", ({ value, node, record }) => {
  // a computed status may send the look of a word of its own with the row
  const look =
    (record[`${node.field}_look`] as Look | undefined) ??
    node.looks?.[text(value)];
  // an empty choice is drawn empty, not as an empty badge
  return value === "" && !look ? null : <Status value={value} look={look} />;
});
fields.add("kind", ({ value, record }) => {
  const icon = (KIND_ICONS as Record<string, string>)[text(record.kind)];
  return (
    <span className={styles.kind}>
      {icon && <Icon name={icon} />}
      <span>{text(value)}</span>
    </span>
  );
});
fields.add("observed", Observed);
fields.add("environment_type", EnvironmentType);
fields.add("reference", Reference);
fields.add("time", Time);
/** When a repository's trigger link was made and last called; its secret is never sent. */
fields.add("trigger_link", ({ record }) => {
  if (!record.trigger_link) return <span>None</span>;
  const made = new Date(text(record.trigger_created_at));
  const used = record.trigger_used_at
    ? new Date(text(record.trigger_used_at))
    : null;
  return (
    <span className={styles.lines}>
      <span>
        Created {made.toLocaleDateString("en-GB", { dateStyle: "medium" })}
      </span>
      <br />
      <span className={styles.muted}>
        {used ? `Last used ${exactTime(used)}` : "Not used yet"}
      </span>
    </span>
  );
});
fields.add("person", Person);
fields.add("timeline", Timeline);
fields.add("mono", ({ value }) => <code>{text(value)}</code>);
const isObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
/** `{type, id}` names one record and reads as one value, not as two rows; not where the view
 * hides the id. */
const isTarget = (value: unknown, hide: string[]) =>
  isObject(value) &&
  !hide.includes("id") &&
  Object.keys(value).sort().join() === "id,type" &&
  typeof value.id === "number";
/** What a view shows of an object. */
const shownRows = (
  value: Record<string, unknown>,
  hide: string[],
): [string, unknown][] =>
  Object.entries(value).filter(
    ([key, item]) => !hide.includes(key) && !emptied(item, hide),
  );
/** Whether hiding left nothing of a value that holds something: "None" would be untrue of it. */
const emptied = (value: unknown, hide: string[]): boolean =>
  Array.isArray(value)
    ? value.length > 0 && value.every((item) => emptied(item, hide))
    : isObject(value) &&
      Object.keys(value).length > 0 &&
      shownRows(value, hide).length === 0;
/** What has rows of its own stands under its label, not beside it. */
const isGroup = (value: unknown, hide: string[]): boolean =>
  Array.isArray(value)
    ? value.some((item) => isGroup(item, hide))
    : isObject(value) &&
      !isTarget(value, hide) &&
      shownRows(value, hide).length > 0;

/** An object as rows of a label and its value. One grid holds a section, so all its values start
 * at one place; what is nested indents its labels only. */
function Rows({
  value,
  hide,
  depth = 0,
  label,
}: {
  value: unknown;
  hide: string[];
  depth?: number;
  /** What the row above is called; its value does not say it again. */
  label?: string;
}) {
  if (Array.isArray(value)) {
    if (value.length === 0) return "None";
    if (value.length === 1)
      return <Rows value={value[0]} hide={hide} depth={depth} label={label} />;
    return (
      <ul
        className={
          isGroup(value, hide) ? styles.detailEntries : styles.detailList
        }
      >
        {value.map((item, index) => (
          <li key={index} style={{ "--depth": depth } as CSSProperties}>
            <Rows value={item} hide={hide} depth={depth} />
          </li>
        ))}
      </ul>
    );
  }
  if (isTarget(value, hide)) {
    const { type, id } = value as { type: string; id: number };
    return record(type, id, label);
  }
  if (isObject(value)) {
    const rows = shownRows(value, hide);
    if (rows.length === 0) return "None";
    return (
      <dl className={styles.detailRows}>
        {rows.map(([key, item]) => {
          const name = LABELS[key] ?? readable(key.replace(/_at$/, ""));
          const words = named(key, item);
          const group = !words && isGroup(item, hide);
          return (
            <div key={key} style={{ "--depth": depth } as CSSProperties}>
              <dt>{name}</dt>
              <dd className={group ? styles.detailNest : undefined}>
                {words ?? (
                  <Rows
                    value={item}
                    hide={hide}
                    depth={depth + 1}
                    label={name}
                  />
                )}
              </dd>
            </div>
          );
        })}
      </dl>
    );
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (value === null || value === "") return "None";
  return /^\d{4}-\d\d-\d\dT/.test(String(value)) ? (
    <Time value={value} detail />
  ) : (
    String(value)
  );
}
/** The app's word for a kind of record, where the key is not it. */
const TYPES: Record<string, string> = { host: "Server" };
/** One record by its kind and number; the number alone where the label is the kind. */
function record(type: string, id: number, label?: string) {
  const kind = TYPES[type] ?? readable(type);
  return kind === label ? `ID ${id}` : `${kind}, ID ${id}`;
}
/** A key that the tab Plan says in words of its own. */
const LABELS: Record<string, string> = {
  host: TYPES.host,
  unassigned: "Not linked to an environment",
};
/** Words where the value alone would mislead: `shared` is a number of environments or their ids,
 * and an empty digest is one the server holds back. */
function named(key: string, value: unknown) {
  if (key === "digest" && value === "") return "Not shown";
  if (key === "host" && typeof value === "number")
    return record(key, value, TYPES.host);
  if (key !== "shared") return null;
  if (typeof value === "number")
    return `${value} environment${value === 1 ? "" : "s"}`;
  if (!Array.isArray(value) || value.length === 0) return null;
  return `Environment ID${value.length === 1 ? "" : "s"} ${value.join(", ")}`;
}
export function readable(key: string) {
  const words = key.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
fields.add("detail_rows", ({ value, node }) => (
  <section aria-label={node.label}>
    {node.block && (
      <h2 className={styles.detailTitle}>
        <LabelUnit label={node.label} help={node.help} reading />
      </h2>
    )}
    {value != null && <Rows value={value} hide={node.hide?.split(",") ?? []} />}
  </section>
));
const SIGNS: Record<string, [string, string]> = {
  added: ["+", "Added"],
  dropped: ["−", "Removed"],
};
/** A cell of a `line_table`: a text, or parts that each say whether they are added or removed. */
function Cell({ value, look }: { value: unknown; look?: Look }) {
  if (look) return <Status value={value} look={look} />;
  if (!Array.isArray(value)) return text(value);
  return (
    <ul className={styles.parts}>
      {value.map((item, index) => {
        const part = object(item);
        const sign = SIGNS[text(part.change)];
        return (
          <li key={index} data-change={text(part.change)}>
            {sign && (
              <>
                <span aria-hidden="true">{sign[0]} </span>
                <span className={shell.srOnly}>{sign[1]}: </span>
              </>
            )}
            {text(part.text)}
          </li>
        );
      })}
    </ul>
  );
}
/** Columns with weights share the width by them; without any, equally. */
function Widths({ columns }: { columns: { name: string; weight?: number }[] }) {
  if (!columns.some((column) => column.weight)) return null;
  const total = columns.reduce((sum, one) => sum + (one.weight ?? 1), 0);
  return (
    <colgroup>
      {columns.map((one) => (
        <col
          key={one.name}
          style={{ width: `${(100 * (one.weight ?? 1)) / total}%` }}
        />
      ))}
    </colgroup>
  );
}
const empty = (value: unknown) =>
  Array.isArray(value) ? value.length === 0 : text(value) === "";
fields.add("line_table", ({ value, node, add }) => {
  const rows = Array.isArray(value) ? value.map(object) : [];
  // A table this person can edit has the columns it has then, so Edit moves none (decision 0223).
  const writable = Boolean(add);
  // Of another, a column that is empty in every row is left out, as the phone view does.
  const columns = node.columns?.filter(
    (column) =>
      writable ||
      rows.length === 0 ||
      rows.some((row) => !empty(row[column.name])),
  );
  return (
    <div
      className={`${styles.frame} ${layout.stacked}`}
      role="region"
      aria-label={node.label}
      tabIndex={0}
      data-lines={(writable && node.input?.reorderable === false) || undefined}
    >
      <table className={`${styles.table} ${styles.lineTable}`}>
        <caption>
          <LabelUnit label={node.label} help={node.help} reading />
        </caption>
        <Widths columns={columns ?? []} />
        <thead>
          <tr>
            {columns?.map((column) => (
              <th key={column.name} scope="col">
                {column.label}
              </th>
            ))}
            {writable && (
              <th scope="col">
                <span className={styles.sr}>Row actions</span>
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && !writable && (
            <tr>
              <td colSpan={columns?.length} className={styles.muted}>
                No {node.label.toLowerCase()} yet.
              </td>
            </tr>
          )}
          {Array.isArray(value) &&
            value.map((row, index) => (
              <tr key={index}>
                {columns?.map((column, at) => (
                  <td
                    key={column.name}
                    // a phone leaves an empty value out, unless Edit would bring it back
                    data-empty={
                      (!writable && empty(object(row)[column.name])) ||
                      undefined
                    }
                  >
                    <span className="phone-label">{column.label}</span>
                    {at === 0 && object(row).production === true && (
                      <ProductionSign />
                    )}
                    <Cell
                      value={object(row)[column.name]}
                      look={object(row)[`${column.name}_look`] as Look}
                    />
                  </td>
                ))}
                {writable && <td className={styles.rowActions} />}
              </tr>
            ))}
          {add && (
            <AddRow
              span={(columns?.length ?? 0) + 1}
              label={node.label}
              singular={node.singular || undefined}
              none={rows.length === 0}
              onAdd={add}
            />
          )}
        </tbody>
      </table>
    </div>
  );
});

export function FieldValue(props: Omit<FieldProps, "value">) {
  const stored = props.record[props.node.field ?? ""];
  // A block draws its own empty table or words; any other field without a value draws nothing.
  if ((stored === undefined || stored === null) && !props.node.block)
    return null;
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
  // A choice is read as its label ("Assigned only"), not its stored value ("assigned"), and a
  // field with a display field as that field's text ("85 %" for 85).
  const value =
    (props.node.widget ?? "text") === "text"
      ? (props.record[props.node.display_field ?? ""] ??
        props.node.input?.choices?.find((choice) => choice.value === stored)
          ?.label ??
        props.node.labels?.[text(stored)] ??
        stored)
      : stored;
  const Widget = fields.get(props.node.widget ?? "text");
  return Widget ? <Widget {...props} value={value} /> : null;
}
