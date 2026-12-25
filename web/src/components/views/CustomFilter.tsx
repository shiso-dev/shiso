import { lazy, Suspense, useId, useRef, useState } from "react";
import { allChosen } from "../../lib/choosing";
import type { FilterOption } from "../../lib/view-types";
import { FieldHelp } from "../ui/FieldHelp";
import { ChoiceList, Select } from "../ui/Select";
import styles from "./Views.module.css";
import { later } from "../../lib/error-routing";
const ReferencePicker = lazy(later(() => import("./ReferencePicker")));
export function CustomFilter({
  fields,
  apply,
}: {
  fields: FilterOption[];
  apply: (leaf: unknown[]) => void;
}) {
  const id = useId();
  const [key, setKey] = useState(fields[0].key);
  const [operator, setOperator] = useState(fields[0].operators[0] ?? "=");
  const [value, setValue] = useState("");
  const [references, setState] = useState<(string | number)[]>([]);
  // read after a wait for the picker, which may just have taken one
  const picked = useRef(references);
  const setReferences = (next: (string | number)[]) => {
    picked.current = next;
    setState(next);
  };
  const [error, setError] = useState("");
  const field = fields.find((field) => field.key === key)!;
  const multiple = ["in", "not in"].includes(operator);
  async function submit() {
    if (field.endpoint && !(await allChosen(`${id}-value`))) return;
    try {
      const numeric = ["integer", "number"].includes(field.type);
      const values = field.endpoint
        ? // the picker gives the record's number as text
          picked.current.map((item) => (numeric ? Number(item) : item))
        : (multiple ? value.split(",") : [value]).map((item) => {
            if (!item.trim())
              throw new Error("Enter a value for this condition.");
            if (numeric) {
              const number = Number(item);
              if (
                !Number.isFinite(number) ||
                (field.type === "integer" && !Number.isInteger(number))
              )
                throw new Error("Enter a valid number.");
              return number;
            }
            return field.type === "datetime"
              ? new Date(item).toISOString()
              : item.trim();
          });
      if (!values.length) throw new Error("Choose a value for this condition.");
      apply([key, operator, multiple ? values : values[0]]);
    } catch (error) {
      setError(
        error instanceof Error ? error.message : "Check this condition.",
      );
    }
  }
  return (
    <div className={styles.builder}>
      <label htmlFor={`${id}-field`}>Field</label>
      <Select
        id={`${id}-field`}
        label="Field"
        value={key}
        options={fields.map((item) => ({ value: item.key, label: item.label }))}
        onChange={(next) => {
          setKey(next);
          setValue("");
          setReferences([]);
          setOperator(
            fields.find((item) => item.key === next)?.operators[0] ?? "=",
          );
          setError("");
        }}
      />
      <label htmlFor={`${id}-operator`}>Operator</label>
      <Select
        id={`${id}-operator`}
        label="Operator"
        value={operator}
        options={field.operators.map((item) => ({ value: item, label: item }))}
        onChange={(next) => {
          setOperator(next);
          setReferences([]);
        }}
      />
      <label htmlFor={`${id}-value`}>{multiple ? "Values" : "Value"}</label>
      {field.endpoint ? (
        <Suspense fallback={null}>
          <ReferencePicker
            // a new field or operator starts with an empty box
            key={`${key} ${operator}`}
            id={`${id}-value`}
            of={field.label}
            label={multiple ? "Values" : "Value"}
            endpoint={field.endpoint}
            value={multiple ? null : references[0]}
            initialLabel=""
            onChange={(item) =>
              setReferences(
                item == null
                  ? []
                  : multiple
                    ? [...new Set([...picked.current, item])]
                    : [item],
              )
            }
          />
          {multiple && references.length > 0 && (
            <p>
              {references.length} selected{" "}
              <button
                type="button"
                className={styles.textButton}
                onClick={() => setReferences([])}
              >
                Clear
              </button>
            </p>
          )}
        </Suspense>
      ) : field.choices.length ? (
        multiple ? (
          <ChoiceList
            id={`${id}-value`}
            label="Values"
            value={value.split(",").filter(Boolean)}
            options={field.choices.map((choice) => ({
              value: String(choice.value),
              label: choice.label,
            }))}
            onChange={(next) => setValue(next.join(","))}
          />
        ) : (
          <Select
            id={`${id}-value`}
            label="Value"
            value={value}
            placeholder="Choose a value"
            options={field.choices.map((choice) => ({
              value: String(choice.value),
              label: choice.label,
            }))}
            onChange={setValue}
          />
        )
      ) : (
        <>
          <input
            id={`${id}-value`}
            className={styles.toolInput}
            type={
              field.type === "datetime" && !multiple
                ? "datetime-local"
                : ["number", "integer"].includes(field.type) && !multiple
                  ? "number"
                  : "text"
            }
            value={value}
            onChange={(event) => setValue(event.target.value)}
            aria-describedby={multiple ? `${id}-hint` : undefined}
            list={field.suggestions.length ? `${id}-suggestions` : undefined}
          />
          {field.suggestions.length > 0 && (
            <datalist id={`${id}-suggestions`}>
              {field.suggestions.map((choice) => (
                <option key={choice.value} value={choice.value}>
                  {choice.label}
                </option>
              ))}
            </datalist>
          )}
          {multiple && (
            <p id={`${id}-hint`} className={styles.muted}>
              Separate values with commas.{" "}
              {field.type === "datetime"
                ? "Use dates with time and time zone."
                : ""}
            </p>
          )}
        </>
      )}
      {error && (
        <FieldHelp tone="error" role="alert">
          {error}
        </FieldHelp>
      )}
      <button
        className={styles.button}
        type="button"
        onClick={() => void submit()}
      >
        Apply filter
      </button>
    </div>
  );
}
