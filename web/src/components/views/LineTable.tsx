import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { InputSchema } from "../../lib/view-types";
import { FieldHelp } from "../ui/FieldHelp";
import { Select } from "../ui/Select";
import { Icon } from "./Icon";
import { LabelUnit, WrappingText } from "./FieldInput";
import { AddRow, askedLine } from "./Fields";
import layout from "./MobileRows.module.css";
import styles from "./Views.module.css";

interface Column {
  name: string;
  label: string;
  input: InputSchema;
}
interface Row {
  key: number;
  data: Record<string, unknown>;
}
function objects(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter(
        (item): item is Record<string, unknown> =>
          item !== null && typeof item === "object" && !Array.isArray(item),
      )
    : [];
}
function messages(value: unknown, path = ""): string {
  if (value == null) return "";
  if (Array.isArray(value))
    return value
      .map((item) => messages(item, path))
      .filter(Boolean)
      .join(" ");
  if (typeof value === "object")
    return Object.entries(value)
      .map(([name, item]) => messages(item, path ? `${path}.${name}` : name))
      .filter(Boolean)
      .join(" ");
  return `${path ? `${path}: ` : ""}${String(value)}`;
}
function indexedError(errors: unknown, index: number): unknown {
  if (Array.isArray(errors)) return errors[index];
  if (errors && typeof errors === "object")
    return (errors as Record<string, unknown>)[String(index)];
}
function attach(errors: unknown, rows: Row[]) {
  return {
    errors,
    byRow: new Map(
      rows.map((row, index) => [row.key, indexedError(errors, index)]),
    ),
  };
}
function fieldError(error: unknown, name: string): string {
  return error && typeof error === "object" && !Array.isArray(error)
    ? messages((error as Record<string, unknown>)[name])
    : "";
}
function otherErrors(error: unknown, names: Set<string>): string {
  return error && typeof error === "object" && !Array.isArray(error)
    ? Object.entries(error)
        .filter(([name]) => !names.has(name))
        .map(([name, value]) =>
          messages(value, name === "non_field_errors" ? "" : name),
        )
        .join(" ")
    : messages(error);
}

export default function LineTable({
  id,
  name,
  label,
  singular = "row",
  help,
  value,
  columns,
  errors,
  disabled,
  reorderable = true,
  onChange,
}: {
  id: string;
  /** The field's name, under which a line may have been asked for before Edit began. */
  name?: string;
  label: string;
  /** The word for one line, from the declaration: the Add button reads "Add person". */
  singular?: string;
  help?: string;
  value: unknown;
  columns: Column[];
  errors?: unknown;
  disabled?: boolean;
  /** False when the rows have no saved order: the Move buttons are not drawn. */
  reorderable?: boolean;
  onChange: (value: Record<string, unknown>[]) => void;
}) {
  const sequence = useRef(0);
  const [rows, setRows] = useState<Row[]>(() =>
    objects(value).map((data) => ({ key: sequence.current++, data })),
  );
  const published = useRef(value);
  const focusNext = useRef<string>("");
  const frame = useRef<HTMLDivElement>(null);
  const names = new Set(columns.map((column) => column.name));
  // Keep server errors attached to the submitted rows when the person reorders them.
  const [attached, setAttached] = useState(() => attach(errors, rows));
  if (attached.errors !== errors) setAttached(attach(errors, rows));
  const rowErrors = attached.byRow;
  useEffect(() => {
    if (value !== published.current) {
      published.current = value;
      setRows(
        objects(value).map((data) => ({ key: sequence.current++, data })),
      );
    }
  }, [value]);
  useLayoutEffect(() => {
    if (focusNext.current) {
      document.getElementById(focusNext.current)?.focus();
      focusNext.current = "";
    }
  }, [rows]);
  useEffect(() => {
    if (errors)
      frame.current
        ?.querySelector<HTMLElement>('[aria-invalid="true"]')
        ?.focus();
  }, [errors, rowErrors]);
  function inputId(row: Row, column = columns[0]?.name) {
    return `${id}-${row.key}-${column ?? "remove"}`;
  }
  function publish(next: Row[]) {
    if (disabled) return;
    published.current = next.map((row) => row.data);
    setRows(next);
    onChange(published.current as Record<string, unknown>[]);
  }
  function add() {
    const row = {
      key: sequence.current++,
      data: Object.fromEntries(
        columns.map((column) => [
          column.name,
          column.input.type === "checkbox" ? false : "",
        ]),
      ),
    };
    focusNext.current = inputId(row);
    publish([...rows, row]);
  }
  useEffect(() => {
    if (askedLine.field !== name) return;
    askedLine.field = "";
    add();
    // once, as the table appears
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  function move(index: number, direction: number) {
    if (disabled || index + direction < 0 || index + direction >= rows.length)
      return;
    const next = [...rows];
    [next[index], next[index + direction]] = [
      next[index + direction],
      next[index],
    ];
    focusNext.current = inputId(rows[index]);
    publish(next);
  }
  function remove(index: number) {
    if (disabled) return;
    const next = rows.filter((_, position) => position !== index);
    focusNext.current = next.length
      ? inputId(next[Math.min(index, next.length - 1)])
      : `${id}-add`;
    publish(next);
  }
  const rootErrors = Array.isArray(errors)
    ? errors.some((item) => item == null || typeof item !== "object")
      ? messages(errors)
      : ""
    : errors && typeof errors === "object"
      ? otherErrors(errors, new Set(rows.map((_, index) => String(index))))
      : messages(errors);
  return (
    <div>
      <div
        id={id}
        className={`${styles.frame} ${layout.stacked}`}
        ref={frame}
        data-lines={!reorderable || undefined}
        role="region"
        tabIndex={0}
        aria-label={`${label} table`}
      >
        <table className={`${styles.table} ${styles.lineTable}`}>
          <caption>
            <LabelUnit label={label} help={help} reading />
          </caption>
          <thead>
            <tr>
              {columns.map((column) => (
                <th scope="col" key={column.name}>
                  {column.label}
                </th>
              ))}
              <th scope="col">
                <span className={styles.sr}>Row actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => {
              const error = rowErrors.get(row.key);
              const other = otherErrors(error, names);
              return (
                <tr key={row.key}>
                  {columns.map((column) => {
                    const spec = column.input;
                    const controlId = inputId(row, column.name);
                    const message = fieldError(error, column.name);
                    const props = {
                      id: controlId,
                      "aria-label": `Row ${index + 1} ${column.label}`,
                      "aria-invalid": message ? (true as const) : undefined,
                      "aria-describedby": message
                        ? `${controlId}-error`
                        : undefined,
                      disabled,
                      required: spec.required,
                    };
                    const change = (nextValue: unknown) =>
                      publish(
                        rows.map((item) =>
                          item.key === row.key
                            ? {
                                ...item,
                                data: {
                                  ...item.data,
                                  [column.name]: nextValue,
                                },
                              }
                            : item,
                        ),
                      );
                    return (
                      <td key={column.name}>
                        <span className="phone-label">{column.label}</span>
                        {spec.type === "select" ? (
                          <Select
                            id={controlId}
                            label={`Row ${index + 1} ${column.label}`}
                            value={String(row.data[column.name] ?? "")}
                            options={spec.choices ?? []}
                            placeholder={`Choose ${column.label.toLowerCase()}`}
                            invalid={Boolean(message)}
                            required={spec.required}
                            disabled={disabled}
                            describedBy={props["aria-describedby"]}
                            onChange={change}
                          />
                        ) : spec.type === "checkbox" ? (
                          <input
                            {...props}
                            type="checkbox"
                            checked={Boolean(row.data[column.name])}
                            onChange={(event) => change(event.target.checked)}
                          />
                        ) : spec.type === "number" ? (
                          <input
                            {...props}
                            type="number"
                            value={String(row.data[column.name] ?? "")}
                            min={spec.min_value}
                            max={spec.max_value}
                            onChange={(event) =>
                              change(
                                event.target.value === ""
                                  ? ""
                                  : Number(event.target.value),
                              )
                            }
                          />
                        ) : spec.type === "password" ? (
                          // a secret is taken to the letter, so an input: no break becomes a space
                          <input
                            {...props}
                            type="text"
                            value={String(row.data[column.name] ?? "")}
                            maxLength={spec.max_length}
                            minLength={spec.min_length}
                            onChange={(event) => change(event.target.value)}
                          />
                        ) : (
                          <WrappingText
                            {...props}
                            inputMode={spec.inputmode}
                            value={String(row.data[column.name] ?? "")}
                            maxLength={spec.max_length}
                            minLength={spec.min_length}
                            onText={change}
                          />
                        )}
                        {message && (
                          <FieldHelp tone="error" id={`${controlId}-error`}>
                            {message}
                          </FieldHelp>
                        )}
                      </td>
                    );
                  })}
                  <td className={styles.rowActions}>
                    {reorderable && (
                      <>
                        <button
                          type="button"
                          className={styles.button}
                          aria-label={`Move row ${index + 1} up`}
                          disabled={disabled || index === 0}
                          onClick={() => move(index, -1)}
                        >
                          Move up
                        </button>
                        <button
                          type="button"
                          className={styles.button}
                          aria-label={`Move row ${index + 1} down`}
                          disabled={disabled || index === rows.length - 1}
                          onClick={() => move(index, 1)}
                        >
                          Move down
                        </button>
                      </>
                    )}
                    <button
                      id={`${id}-${row.key}-remove`}
                      type="button"
                      className={styles.iconButton}
                      aria-label={`Remove ${String(row.data[columns[0]?.name] ?? "").trim() || `row ${index + 1}`}`}
                      disabled={disabled}
                      onClick={() => remove(index)}
                    >
                      <Icon name="trash-2" />
                    </button>
                    {other && (
                      <FieldHelp tone="error">
                        Row {index + 1}: {other}
                      </FieldHelp>
                    )}
                  </td>
                </tr>
              );
            })}
            <AddRow
              id={`${id}-add`}
              span={columns.length + 1}
              label={label}
              singular={singular}
              none={rows.length === 0}
              disabled={disabled}
              onAdd={add}
            />
          </tbody>
        </table>
      </div>
      {rootErrors && <FieldHelp tone="error">{rootErrors}</FieldHelp>}
    </div>
  );
}
