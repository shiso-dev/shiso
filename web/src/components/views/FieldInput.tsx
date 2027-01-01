import { lazy, Suspense, type ComponentProps, type ReactNode } from "react";
import type { RecordForm } from "../../lib/use-record-form";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { fields, text } from "./Fields";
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
const BADGES = new Set(["status", "environment_type"]);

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
      inForm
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
  describes,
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
  issue?: ReactNode;
  /** The id of a text beside the field that a screen reader says with it. */
  describes?: string;
  /** Draw the value as plain text instead of an input. */
  readOnly?: boolean;
}) {
  const name = node.field!;
  const spec = node.input!;
  const id = inputId(form, node);
  const error = form.errors.fields[name];
  const value = form.values[name];
  // A choice that reads as a badge is that badge in its field too.
  const Badge =
    value && BADGES.has(node.widget ?? "")
      ? fields.get(node.widget!)
      : undefined;
  // the view's help, behind the label's mark, stands for the field's own (as in Odoo)
  const hint = node.help ? undefined : spec.help_text;
  const describedBy =
    [
      node.help && `${id}-help`,
      hint && `${id}-hint`,
      error && `${id}-error`,
      issue && `${id}-issue`,
      describes,
    ]
      .filter(Boolean)
      .join(" ") || undefined;
  const shortName =
    parent && text(value).startsWith(`${parent} / `)
      ? text(value).slice(parent.length + 3)
      : text(value);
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
      data-required={(title && spec.required) || undefined}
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
              wrap
              onChange={(next) => form.set(name, next)}
            />
          </Suspense>
        ) : spec.type === "lines" ? (
          <Suspense fallback={null}>
            <LineTable
              id={id}
              name={name}
              label={node.label}
              singular={node.singular || undefined}
              help={node.help}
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
            shown={
              Badge && (
                <Badge value={value} node={node} record={{} as RecordData} />
              )
            }
            placeholder={placeholder ?? `Choose ${node.label.toLowerCase()}`}
            invalid={Boolean(error)}
            required={spec.required}
            disabled={form.pending}
            describedBy={describedBy}
            onChange={(next) => form.set(name, next)}
          />
        ) : title && spec.type === "text" ? (
          <WrappingText
            {...props}
            // the box is as wide as what it shows: a long placeholder would hold the star away
            placeholder={value ? undefined : placeholder}
            value={shortName}
            maxLength={spec.max_length}
            minLength={spec.min_length}
            onText={(next) => form.set(name, next)}
          />
        ) : (
          <input
            {...props}
            placeholder={placeholder}
            type={spec.type === "datetime" ? "datetime-local" : spec.type}
            inputMode={spec.inputmode}
            // a record form is never a login: browsers must not fill saved logins into it
            autoComplete={spec.type === "password" ? "new-password" : "off"}
            value={spec.type === "checkbox" ? undefined : shortName}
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
      {node.help && (
        <span id={`${id}-help`} hidden>
          {node.help}
        </span>
      )}
      {hint && <FieldHelp id={`${id}-hint`}>{hint}</FieldHelp>}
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

/** Once, as it is drawn: the first cursor stands at the end of the text, as in an input. */
const toEnd = (area: HTMLTextAreaElement | null) =>
  area?.setSelectionRange(area.value.length, area.value.length);

/** One line of text that wraps as it is read and grows with it: Enter saves, as in an input, and
 * no line break gets in. */
export function WrappingText({
  onText,
  ...props
}: ComponentProps<"textarea"> & { onText: (text: string) => void }) {
  return (
    <textarea
      {...props}
      ref={toEnd}
      rows={1}
      data-wraps
      autoComplete="off"
      onKeyDown={(event) => {
        if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
        event.preventDefault();
        event.currentTarget.form?.requestSubmit();
      }}
      onChange={(event) => onText(event.target.value.replace(/[\r\n]+/g, " "))}
    />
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
  inForm = false,
}: {
  label: string;
  htmlFor?: string;
  required?: boolean;
  /** Reading draws no asterisk. In Edit it takes no layout width (it hangs after the label, or after
   * the "?"), so Edit moves nothing. */
  reading?: boolean;
  help?: string;
  /** The label of a field being filled in: the Tab key passes its help. */
  inForm?: boolean;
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
    <span className={styles.labelUnit} data-required={required || undefined}>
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
          <HelpTip text={help} label={label} skipTab={inForm} />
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
  unseen = false,
  children,
}: {
  label: ReactNode;
  htmlFor?: string;
  required?: boolean;
  help?: string;
  field?: boolean;
  /** The row keeps its room and shows nothing. */
  unseen?: boolean;
  children: ReactNode;
}) {
  return (
    <>
      <dt data-unseen={unseen || undefined}>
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
      <dd data-unseen={unseen || undefined}>
        {field ? <div className={styles.fieldInput}>{children}</div> : children}
      </dd>
    </>
  );
}
