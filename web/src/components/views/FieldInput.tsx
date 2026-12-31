import { lazy, Suspense, type ReactNode } from "react";
import type { RecordForm } from "../../lib/use-record-form";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { text } from "./Fields";
import { FieldHelp } from "../ui/FieldHelp";
import { Select } from "../ui/Select";
import { HelpTip } from "../ui/Tooltip";
import { Icon } from "./Icon";
import styles from "./Views.module.css";
import { later } from "../../lib/error-routing";
import { loadLines, loadPicker } from "./record-form-code";

const ReferencePicker = lazy(later(loadPicker));
const LineTable = lazy(later(loadLines));

/** A yes or no, also one that is kept as text ("true", "1"). */
function isOn(value: unknown) {
  return typeof value === "string"
    ? ["true", "1"].includes(value.toLowerCase())
    : Boolean(value);
}

/** The accessible name of a writable field: its label. A required field has a dot after its
 * label (drawn by CSS from `data-required`) and the `required` attribute (decisions 0122, 0130). */
export function inputLabel(node: ViewNode) {
  return node.label;
}
export function inputId(form: RecordForm, node: ViewNode) {
  return `${form.prefix}-${node.field}`;
}

/** A row label: the field name, with the mandatory dot when the field is required. */
export function InputLabel({
  node,
  form,
}: {
  node: ViewNode;
  form: RecordForm;
}) {
  return (
    <LabelUnit
      label={node.label}
      htmlFor={inputId(form, node)}
      required={node.input?.required}
      help={node.help}
    />
  );
}

/** One writable field as its control, with help and error text. The label is drawn by the
 * caller (a row label, or the title). `title` marks the record's name field. */
export function FieldInput({
  node,
  form,
  record,
  title = false,
  placeholder,
  parent = "",
  issue,
  readOnly = false,
}: {
  node: ViewNode;
  form: RecordForm;
  record?: RecordData;
  title?: boolean;
  placeholder?: string;
  /** The title's parent name: the input shows the name without its "Parent / " prefix, as view mode does
   * (0122); the stored name changes only when the person types. */
  parent?: string;
  /** A warning that is not an error: the field is amber-tinted and says why. */
  issue?: string;
  /** Draw the value as plain text instead of an input. */
  readOnly?: boolean;
}) {
  const name = node.field!;
  const spec = node.input!;
  const id = inputId(form, node);
  const error = form.errors.fields[name];
  const value = form.values[name];
  const describedBy =
    [
      spec.help_text && `${id}-hint`,
      error && `${id}-error`,
      issue && `${id}-issue`,
    ]
      .filter(Boolean)
      .join(" ") || undefined;
  const props = {
    id,
    name,
    "aria-invalid": error ? (true as const) : undefined,
    "aria-describedby": describedBy,
    required: spec.required,
    "aria-required": spec.required || undefined,
    disabled: form.pending,
  };
  return (
    <div
      className={styles.fieldInput}
      data-title={title || undefined}
      // a field of the record itself, which Edit may give the cursor to; a line table is a list
      data-field={(!readOnly && spec.type !== "lines") || undefined}
      data-state={error ? "error" : issue ? "issue" : undefined}
    >
      <div className={styles.fieldControl}>
        {readOnly ? (
          <div className={styles.readonly}>
            {spec.choices?.find((choice) => choice.value === value)?.label ??
              text(value)}
          </div>
        ) : spec.type === "reference" ? (
          <Suspense fallback={null}>
            <ReferencePicker
              id={id}
              label={inputLabel(node)}
              endpoint={spec.endpoint!}
              value={value}
              initialLabel={text(record?.[node.display_field ?? ""])}
              required={spec.required}
              disabled={form.pending}
              invalid={Boolean(error)}
              describedBy={describedBy}
              onChange={(next) => form.set(name, next)}
            />
          </Suspense>
        ) : spec.type === "lines" ? (
          <Suspense fallback={null}>
            <LineTable
              id={id}
              label={node.label}
              singular={node.singular || undefined}
              value={value}
              columns={spec.columns ?? []}
              reorderable={spec.reorderable !== false}
              errors={form.rawErrors[name]}
              disabled={form.pending}
              onChange={(next) => form.set(name, next)}
            />
          </Suspense>
        ) : spec.type === "select" ? (
          <Select
            id={id}
            label={node.label}
            value={text(value)}
            options={spec.choices ?? []}
            placeholder={`Choose ${node.label.toLowerCase()}`}
            invalid={Boolean(error)}
            required={spec.required}
            disabled={form.pending}
            describedBy={describedBy}
            onChange={(next) => form.set(name, next)}
          />
        ) : (
          <input
            {...props}
            placeholder={placeholder}
            type={spec.type === "datetime" ? "datetime-local" : spec.type}
            inputMode={spec.inputmode}
            // a record form is never a login: browsers must not fill saved logins into it
            autoComplete={spec.type === "password" ? "new-password" : "off"}
            value={
              spec.type === "checkbox"
                ? undefined
                : parent && text(value).startsWith(`${parent} / `)
                  ? text(value).slice(parent.length + 3)
                  : text(value)
            }
            checked={spec.type === "checkbox" ? isOn(value) : undefined}
            maxLength={spec.max_length}
            minLength={spec.min_length}
            min={spec.min_value}
            max={spec.max_value}
            onChange={(event) =>
              form.set(
                name,
                spec.type === "checkbox"
                  ? // a yes or no kept as text is sent as text
                    typeof value === "string"
                    ? String(event.target.checked)
                    : event.target.checked
                  : spec.type === "number" && event.target.value !== ""
                    ? Number(event.target.value)
                    : event.target.value,
              )
            }
          />
        )}
        {(error || issue) && (readOnly || spec.type !== "lines") && (
          <span
            className={styles.fieldEnd}
            data-tone={error ? "error" : "issue"}
          >
            <Icon name={error ? "circle-x" : "triangle-alert"} />
          </span>
        )}
      </div>
      {spec.help_text && (
        <FieldHelp id={`${id}-hint`}>{spec.help_text}</FieldHelp>
      )}
      {issue && !error && (
        <FieldHelp id={`${id}-issue`} tone="issue">
          {issue}
        </FieldHelp>
      )}
      {error && spec.type !== "lines" && (
        <FieldHelp id={`${id}-error`} tone="error">
          {error.join(" ")}
        </FieldHelp>
      )}
    </div>
  );
}

// The label and field building block (decision 0137): every screen draws its pairs here.
/** A label cell: the name (wrapping inside the label column), then the mandatory mark and the
 * help "?" at one fixed distance after its last word, a word joiner keeping them on one line (decision 0137). `htmlFor` makes the name
 * a <label>; without it (a record in read mode) the name is plain text. */
export function LabelUnit({
  label,
  htmlFor,
  required = false,
  reading = false,
  help,
}: {
  label: string;
  htmlFor?: string;
  required?: boolean;
  /** Reading draws no asterisk. In Edit it takes no layout width (it hangs after the label, or after
   * the "?"), so Edit moves nothing. */
  reading?: boolean;
  help?: string;
}) {
  const mark = required && !reading && (
    <span className={styles.requiredMark} aria-hidden="true">
      *
    </span>
  );
  const name = (
    <>
      {label}
      {!help && mark}
    </>
  );
  return (
    <span className={styles.labelUnit}>
      {htmlFor ? (
        <label htmlFor={htmlFor} data-required={required || undefined}>
          {name}
        </label>
      ) : (
        <span>{name}</span>
      )}
      {help && (
        <span className={styles.labelGlue}>
          {" "}
          <HelpTip text={help} label={label} />
          {mark && (
            <span
              className={styles.requiredMark}
              data-after-help
              aria-hidden="true"
            >
              *
            </span>
          )}
        </span>
      )}
    </span>
  );
}

/** A group of label and field pairs on the page grid: the one place that draws them. */
/** `fixed`: one width for the labels, where rows come and go and the values must not move. */
export function FieldGroup({
  children,
  fixed,
}: {
  children: ReactNode;
  fixed?: boolean;
}) {
  return (
    <dl className={fixed ? `${styles.kv} ${styles.kvFixed}` : styles.kv}>
      {children}
    </dl>
  );
}

/** One pair: the label cell and the field cell. `field` wraps the control in the engine's field
 * box (with its hint and error lines); a record's read-only value goes in without it. */
export function FieldRow({
  label,
  htmlFor,
  required,
  help,
  field = true,
  children,
}: {
  label: ReactNode;
  htmlFor?: string;
  required?: boolean;
  help?: string;
  field?: boolean;
  children: ReactNode;
}) {
  return (
    <>
      <dt>
        {typeof label === "string" ? (
          <LabelUnit
            label={label}
            htmlFor={htmlFor}
            required={required}
            help={help}
          />
        ) : (
          label
        )}
      </dt>
      <dd>
        {field ? <div className={styles.fieldInput}>{children}</div> : children}
      </dd>
    </>
  );
}
