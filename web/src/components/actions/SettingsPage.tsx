import { useEffect } from "react";
import {
  queryOptions,
  useQuery,
  type QueryClient,
} from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import { useServices } from "../../lib/services";
import { usePageLocation } from "../../lib/use-page-location";
import {
  inputId,
  FieldGroup,
  FieldInput,
  FieldRow,
  InputLabel,
} from "../views/FieldInput";
import type { RecordForm } from "../../lib/use-record-form";
import type { RecordData, ViewMetadata, ViewNode } from "../../lib/view-types";
import { Button } from "../ui/Button";
import { FieldHelp } from "../ui/FieldHelp";
import { RecordFormHost } from "../views/RecordForm";
import { RecordLink } from "../views/RecordLink";
import { RequestState } from "../views/RequestState";
import { notify } from "../Toasts";
import styles from "../views/Views.module.css";

type Field = {
  name: string;
  label: string;
  help: string;
  value_input: {
    type?: "select" | "checkbox" | "time" | "text";
    inputmode?: "numeric";
    choices?: { value: string; label: string }[];
  };
  default: string;
  default_text: string;
  minimum: number | null;
  maximum: number | null;
  warning: string;
  warning_level: string;
  other_warning: string;
};
type Section = RecordData & {
  form: { heading: string; fields: Field[] }[];
  different_for: {
    model: string;
    level: string;
    id: string;
    name: string;
    settings: string[];
    values?: Record<string, string>;
  }[];
};

const ENDPOINT = "/api/v1/settings/";
const YES_NO = [
  { value: "true", label: "Yes" },
  { value: "false", label: "No" },
];

/** One section as a record of the record form: it is saved at `<endpoint><section>`. */
const sectionQuery = (section: string) =>
  queryOptions({
    queryKey: ["record", ENDPOINT, section],
    queryFn: async () =>
      ({
        ...(await readJSON<Record<string, unknown>>(`${ENDPOINT}${section}`)),
        id: section,
        actions: { edit: { allowed: true } },
      }) as unknown as Section,
    staleTime: 0,
  });

/** The read the route loader makes before this page replaces the screen. */
export const queries = (
  _: unknown,
  queryClient: QueryClient,
  _search: string,
  { section }: Record<string, string>,
) => [queryClient.prefetchQuery(sectionQuery(section))];

const chooses = (field: Field) =>
  field.value_input.type === "checkbox" || field.value_input.type === "select";

/** A yes or no is stored as any of its words; the selection has one for each. */
function choiceOf(field: Field, stored: string) {
  if (field.value_input.type !== "checkbox" || stored === "") return stored;
  return ["true", "1"].includes(stored.toLowerCase()) ? "true" : "false";
}

function node(field: Field): ViewNode {
  const { type, inputmode, choices } = field.value_input;
  const preset = choiceOf(field, field.default);
  return {
    type: "field",
    key: field.name,
    field: field.name,
    label: field.label,
    help: field.help,
    input: {
      type: chooses(field) ? "select" : (type ?? "text"),
      inputmode,
      required: false,
      choices: chooses(field)
        ? (type === "checkbox" ? YES_NO : choices!).map((choice) => ({
            value: choice.value,
            label:
              choice.value === preset
                ? `${choice.label} (default)`
                : choice.label,
          }))
        : undefined,
    },
  };
}

/** What the amber line says: of the stored value what the server says of it, of a typed one
 * that is not saved yet the sentence for a value outside the range. */
function warningOf(field: Field, typed: string, stored: string) {
  if (typed === stored) return field.other_warning;
  const counts = Number(typed || field.default);
  const outside =
    (field.minimum !== null && counts < field.minimum) ||
    (field.maximum !== null && counts > field.maximum);
  return outside ? field.warning : "";
}

function SettingRow({
  field,
  form,
  stored,
}: {
  field: Field;
  form: RecordForm;
  stored: string;
}) {
  const drawn = node(field);
  const typed = String(form.values[field.name] ?? "");
  const preset = choiceOf(field, field.default);
  const warning = warningOf(field, typed, stored);
  // A selection holds one of its words; choosing the default's puts the default back.
  const shown = chooses(field)
    ? {
        ...form,
        values: { ...form.values, [field.name]: choiceOf(field, typed) },
        set: (name: string, value: unknown) =>
          form.set(name, value === preset ? "" : value),
      }
    : form;
  const changed = typed !== "" && choiceOf(field, typed) !== preset;
  // a time box has no grey text to show the default in
  const unsaid = field.value_input.type === "time" && typed === "";
  const reset = changed && (
    <Button kind="link" onPress={() => form.set(field.name, "")}>
      Reset
    </Button>
  );
  // a stored value is reset from the amber line; a typed one is still to be saved or discarded
  const issue = warning ? (
    <>
      {warning}
      {typed === stored && reset}
    </>
  ) : undefined;
  // room for the longest amber sentence, however many lines it takes at this width
  const room =
    field.warning.length > field.other_warning.length
      ? field.warning
      : field.other_warning;
  return (
    <FieldRow field={false} label={<InputLabel node={drawn} form={form} />}>
      <div className={styles.settingField} data-room={room || undefined}>
        <div>
          <FieldInput
            node={drawn}
            form={shown}
            issue={issue}
            placeholder={
              chooses(field)
                ? `${field.default_text} (default)`
                : field.default_text
            }
          />
          {(changed || unsaid) && !issue && !form.errors.fields[field.name] && (
            <FieldHelp>
              Default: {field.default_text}
              {reset}
            </FieldHelp>
          )}
        </div>
      </div>
    </FieldRow>
  );
}

/** The field the address names (`#field=...`) is brought into view and given the cursor, once. */
function useNamedField(form: RecordForm) {
  const { hash } = usePageLocation();
  useEffect(() => {
    const name = new URLSearchParams(hash).get("field");
    const found = form.nodes.find((each) => each.field === name);
    if (!found) return;
    // after the router has put the page where it was
    const frame = requestAnimationFrame(() => {
      const box = document.getElementById(inputId(form, found));
      box?.scrollIntoView?.({ block: "center" });
      box?.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
    // once for each address: typing and saving draw the page again
  }, [hash]); // eslint-disable-line react-hooks/exhaustive-deps
}

/** Where the records with a value of their own are listed, by the model's menu entry. */
function DifferentFor({ data }: { data: Section }) {
  const { navigation } = useServices();
  const items = navigation.apps.flatMap((app) => app.items);
  const labels = new Map(
    data.form.flatMap((group) =>
      group.fields.map((field) => [field.name, field.label]),
    ),
  );
  if (!data.different_for.length) return null;
  return (
    <section>
      <h2>Different for</h2>
      <ul className={styles.differentFor}>
        {data.different_for.map((own) => {
          const route = items.find(
            (item) =>
              item.action.type === "window" &&
              item.action.model?.toLowerCase() === own.model,
          )?.route;
          return (
            <li key={`${own.model}/${own.id}`}>
              <span>
                {route ? (
                  <RecordLink to={`${route}/${own.id}`} label={own.name} />
                ) : (
                  own.name
                )}{" "}
                <span className={styles.muted}>({own.level})</span>
              </span>
              <span>
                {own.settings.map((name) => (
                  <span key={name}>
                    {labels.get(name)}
                    {own.values && `: ${own.values[name]}`}
                  </span>
                ))}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Fields({ data, form }: { data: Section; form: RecordForm }) {
  useNamedField(form);
  return (
    // a record's sheet: the line with Save and Discard stays in view by the same rule
    <article
      data-record-sheet
      className={`${styles.sheet} ${styles.settingsSheet}`}
    >
      <section>
        <div className={styles.groups} data-grid>
          {data.form.map((group) => (
            <div key={group.heading} className={styles.column}>
              <section>
                {group.heading && <h2>{group.heading}</h2>}
                <FieldGroup>
                  {group.fields.map((field) => (
                    <SettingRow
                      key={field.name}
                      field={field}
                      form={form}
                      stored={String(data[field.name] ?? "")}
                    />
                  ))}
                </FieldGroup>
              </section>
            </div>
          ))}
        </div>
      </section>
      <DifferentFor data={data} />
    </article>
  );
}

function SectionForm({ data }: { data: Section }) {
  const section = String(data.id);
  const config = {
    model: "configuration.Setting",
    endpoint: ENDPOINT,
    route: `/settings/${section}`,
    label: section,
  };
  const metadata = {
    form: {
      type: "form",
      key: "settings",
      label: "",
      children: data.form.flatMap((group) => group.fields.map(node)),
    },
    create: { allowed: false },
  } as unknown as ViewMetadata;
  return (
    <RecordFormHost
      config={config}
      metadata={metadata}
      record={data}
      stays
      saved={() => notify("Changes saved.")}
      discard={() => {}}
    >
      {(form) => <Fields data={data} form={form} />}
    </RecordFormHost>
  );
}

/** A page of Settings, drawn from what the server says of one section of settings: all its values
 * at once, saved together (decision 0122: the record form). */
export default function SettingsPage({
  parameters,
}: {
  parameters: Record<string, string>;
}) {
  const { section } = parameters;
  const read = useQuery({ ...sectionQuery(section), retryOnMount: false });
  if (!read.data)
    return (
      <div className={styles.sheet}>
        <RequestState error={read.error} retry={() => void read.refetch()} />
      </div>
    );
  return <SectionForm key={section} data={read.data} />;
}
