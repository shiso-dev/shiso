// A setting as a field, on its page in Settings and on a record: what both share, and the record's
// own value, which is grey and named while it is inherited.
import type { ReactNode } from "react";
import { useServices } from "../../lib/services";
import type { RecordForm } from "../../lib/use-record-form";
import type { RecordData, ValueInfo, ViewNode } from "../../lib/view-types";
import { FieldHelp } from "../ui/FieldHelp";
import { FieldInput, inputId, LabelUnit } from "./FieldInput";
import { RecordLink } from "./RecordLink";
import styles from "./Views.module.css";

export const YES_NO = [
  { value: "true", label: "Yes" },
  { value: "false", label: "No" },
];
/** The choice that empties a selection: the inherited value counts again. */
const BACK = "inherit";
const UNKNOWN = "SHISO cannot tell which server counts here.";
/** The model whose records a value of each level stands on. */
const MODELS: Record<string, string> = {
  client: "tenancy.client",
  project: "tenancy.project",
  environment: "tenancy.environment",
  server: "agents.host",
};

type Inherited = {
  value: string | null;
  source: { level: string; id: string; name: string } | null;
  /** Why the stored own value is impossible now. */
  problem?: string;
};

/** Where the records of a model are, by its menu entry. */
export function useRecordRoute() {
  const { navigation } = useServices();
  return (model: string) =>
    navigation.apps
      .flatMap((app) => app.items)
      .find(
        (item) =>
          item.action.type === "window" &&
          item.action.model?.toLowerCase() === model,
      )?.route;
}

/** A yes or no is stored as any of its words; the selection has one for each. */
export function choiceOf(type: string | undefined, stored: string) {
  if (type !== "checkbox" || stored === "") return stored;
  return ["true", "1"].includes(stored.toLowerCase()) ? "true" : "false";
}

export function outsideRange(
  limits: { minimum: number | null; maximum: number | null },
  counts: string,
) {
  const number = Number(counts);
  return (
    (limits.minimum !== null && number < limits.minimum) ||
    (limits.maximum !== null && number > limits.maximum)
  );
}

/** Keeps the room of the line under a field, for the longest sentence it may hold. */
export function SettingBox({
  room,
  children,
}: {
  room: string;
  children: ReactNode;
}) {
  return (
    <div className={styles.settingField} data-room={room || undefined}>
      <div>{children}</div>
    </div>
  );
}

/** "2,000" for the digits of a number; a year or a text keeps its own. */
export const grouped = (inputmode: string | undefined, value: string) =>
  inputmode === "numeric" && /^\d+$/.test(value)
    ? Number(value).toLocaleString("en-US")
    : value;

/** A stored value as it is read: Yes, the label of a choice, "No limit", "10,000". */
function wordsOf(node: ViewNode, value: string) {
  const { type, choices, inputmode } = node.input!;
  if (type === "checkbox")
    return choiceOf(type, value) === "true" ? "Yes" : "No";
  const choice = choices?.find((each) => each.value === value);
  if (choice) return choice.label;
  if (value === "0" && node.setting!.zero_word) return node.setting!.zero_word;
  return grouped(inputmode, value);
}

export function holdsSettings(node: ViewNode): boolean {
  return Boolean(node.setting) || Boolean(node.children?.some(holdsSettings));
}

/** A subject's heading, as a link to its page in Settings for whoever may open that. */
export function SubjectLabel({ label }: { label: string }) {
  const { navigation } = useServices();
  const page = navigation.apps
    .flatMap((app) => app.items)
    .find(
      (item) => item.label === label && item.route.startsWith("/settings/"),
    );
  return page ? (
    <RecordLink to={page.route} label={label} />
  ) : (
    <LabelUnit label={label} reading />
  );
}

export const settingsIntro = (node: ViewNode) => {
  const above = (each: ViewNode): boolean =>
    Boolean(each.setting?.above) || Boolean(each.children?.some(above));
  return above(node)
    ? "Grey values come from Settings, or from the record named below them. Empty a field to use its grey value again."
    : "Grey values come from Settings. Empty a field to use its grey value again.";
};

/** The record's own value of one setting, read or edited in the same place. */
export function OwnValue({
  node,
  record,
  form,
}: {
  node: ViewNode;
  record: RecordData;
  form?: RecordForm;
}) {
  const routeOf = useRecordRoute();
  const name = node.field!;
  const info = node.setting as ValueInfo;
  const inherited: Inherited = (
    record.inherited_settings as Record<string, Inherited> | undefined
  )?.[name] ?? { value: null, source: null };
  const stored = String(record[name] ?? "");
  const typed = form ? String(form.values[name] ?? "") : stored;
  const { value, source, problem } = inherited;
  const words = value === null ? "Unknown" : wordsOf(node, value);
  const route = source && routeOf(MODELS[source.level]);
  const link =
    source &&
    (route ? (
      <RecordLink
        to={`${route}/${source.id}#tab=settings`}
        label={source.name}
      />
    ) : (
      source.name
    ));
  const inheritedLine = `Inherited: ${value === null ? "unknown" : words}`;
  const own = (
    <>
      {inheritedLine}
      {link && <> from {link}</>}
    </>
  );
  const issue =
    typed === stored && problem
      ? problem
      : typed !== "" && outsideRange(info, typed)
        ? info.warning
        : "";
  // a selection names its source in the first choice of its list; closed, it says it here
  const from = source && <>From {link}</>;
  /** The line under the value, the same while reading and editing. */
  const inheritance = typed !== "" ? own : value === null ? UNKNOWN : from;
  const serverFirst = typed !== "" && info.note;
  const longest = [
    info.warning,
    problem ?? "",
    `${inheritedLine}${source ? ` from ${source.name}` : ""}`,
    value === null ? UNKNOWN : "",
  ].reduce((longest, each) => (each.length > longest.length ? each : longest));
  // the second line keeps its room before a value of its own is typed
  const room = info.note ? `${longest}\n${info.note}` : longest;
  const under = (line: ReactNode, tone: "hint" | "issue", id?: string) =>
    (line || serverFirst) && (
      <div className={line ? undefined : styles.noteAlone}>
        {line && (
          <FieldHelp id={id} tone={tone}>
            {line}
          </FieldHelp>
        )}
        {serverFirst && <FieldHelp>{serverFirst}</FieldHelp>}
      </div>
    );

  if (!form) {
    return (
      <SettingBox room={room}>
        <span className={styles.settingValue}>
          {stored !== "" ? (
            <span>{wordsOf(node, stored)}</span>
          ) : (
            <>
              <span className={styles.inherited}>{words}</span>
              {value !== null && (
                <span className={styles.sr}>
                  inherited{source ? "" : " from Settings"}
                </span>
              )}
            </>
          )}
        </span>
        {under(issue || inheritance, issue ? "issue" : "hint")}
      </SettingBox>
    );
  }

  const { type, choices } = node.input!;
  const selects = type === "checkbox" || type === "select";
  const back =
    value === null ? words : `${words} (from ${source?.name ?? "Settings"})`;
  const drawn: ViewNode = selects
    ? {
        ...node,
        input: {
          type: "select",
          required: false,
          choices: [
            { value: BACK, label: back },
            ...(type === "checkbox" ? YES_NO : choices!),
          ],
        },
      }
    : node;
  const shown = selects
    ? {
        ...form,
        values: { ...form.values, [name]: choiceOf(type, typed) },
        set: (field: string, next: unknown) =>
          form.set(field, next === BACK ? "" : next),
      }
    : form;
  const noteId = `${inputId(form, node)}-note`;
  // a time field shows no grey value, so the line carries it
  const note = inheritance || (type === "time" ? inheritedLine : null);
  const noted = !issue && !form.errors.fields[name] && note;
  return (
    <SettingBox room={room}>
      <FieldInput
        node={drawn}
        form={shown}
        record={record}
        issue={issue || undefined}
        placeholder={words}
        describes={
          typed === "" && value !== null ? `${noteId} ${noteId}-source` : noteId
        }
      />
      {typed === "" && value !== null && (
        <span id={`${noteId}-source`} className={styles.sr}>
          inherited from {source?.name ?? "Settings"}
        </span>
      )}
      {under(noted, "hint", noteId)}
    </SettingBox>
  );
}
