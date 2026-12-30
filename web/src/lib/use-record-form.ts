import { useId, useRef, useState, useSyncExternalStore } from "react";
import { WriteError, writeJSON } from "../api/client";
import { formErrors, lineErrors } from "./form-errors";
import { isNetworkError, plainError } from "../api/connection";
import { createIntent } from "./intent";
import { reportError } from "./error-routing";
import { fromLocalInput, toLocalInput } from "./local-time";
import { useServices } from "./services";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
  ViewNode,
} from "./view-types";
import { recordPath } from "../api/model-path";
import { allChosen, holdsWords, watchWords } from "./choosing";

function inputs(node: ViewNode): ViewNode[] {
  return [
    ...(node.input ? [node] : []),
    ...(node.children?.flatMap(inputs) ?? []),
  ];
}
/** Every writable field of the declared form, once each, in declaration order. */
export function formInputs(form: ViewNode) {
  return inputs(form).filter(
    (node, index, all) =>
      all.findIndex((item) => item.field === node.field) === index,
  );
}

/** What is sent: a password input left empty is left out, because the server never shows a secret
 * back and holds the stored one (an empty value would be refused, or would clear it). A date with a
 * time was typed in the person's own time zone and is sent as an exact moment; a time nobody
 * touched is sent as it was stored, to the last digit. */
export function savedValues(
  nodes: ViewNode[],
  values: Record<string, unknown>,
  stored?: RecordData,
) {
  const blank = nodes
    .filter((node) => node.input?.type === "password")
    .map((node) => node.field!)
    .filter((field) => values[field] === "");
  const moments = nodes
    .filter((node) => node.input?.type === "datetime")
    .map((node) => node.field!);
  return Object.fromEntries(
    Object.entries(values)
      .filter(([field]) => !blank.includes(field))
      .map(([field, value]) => [
        field,
        !moments.includes(field)
          ? value
          : stored?.[field] && value === toLocalInput(stored[field])
            ? stored[field]
            : fromLocalInput(value),
      ]),
  );
}

/** The state of one editable record form: values, validation, saving. The declared form draws
 * itself; this holds what it edits (decisions 0084, 0122). */
export function useRecordForm({
  config,
  metadata,
  record,
  defaults = {},
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  record?: RecordData;
  defaults?: Record<string, unknown>;
}) {
  const { queryClient, startData } = useServices();
  const nodes = formInputs(metadata.form);
  const [initial] = useState(() =>
    Object.fromEntries(
      nodes.map((node) => {
        const value =
          record?.[node.field!] ??
          defaults[node.field!] ??
          (record ? undefined : node.input?.default) ??
          (node.input?.type === "checkbox"
            ? false
            : node.input?.type === "reference"
              ? null
              : node.input?.type === "lines"
                ? []
                : "");
        return [
          node.field!,
          node.input?.type === "datetime" ? toLocalInput(value) : value,
        ];
      }),
    ),
  );
  const [values, setValues] = useState<Record<string, unknown>>(initial);
  const [errors, setErrors] = useState<ReturnType<typeof formErrors>>({
    fields: {},
    alert: [],
  });
  const [rawErrors, setRawErrors] = useState<Record<string, unknown>>({});
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  /** The save kept while offline is the same intent when it is sent again (decision 0133). */
  const intent = useRef(createIntent());
  /** The last save got no answer: the changes are kept and saved when the connection is back. */
  const waiting = useRef(false);
  /** The last save was refused in the error dialog (not on the fields): nothing to review here. */
  const reported = useRef(false);
  const done = useRef(false);
  /** The save that is on its way: whoever asks for another gets this one. */
  const running = useRef<Promise<RecordData | null>>(null);
  const prefix = useId();
  // words a record field has not taken are a change too: they are not left behind silently
  const words = useSyncExternalStore(watchWords, () => holdsWords(prefix));
  const dirty =
    !done.current &&
    (words || JSON.stringify(values) !== JSON.stringify(initial));
  // Navigation guards read the latest answers without being rebuilt on every keystroke.
  const latest = useRef({ dirty, values });
  latest.current = { dirty, values };
  const allowed = record
    ? record.actions?.edit?.allowed
    : metadata.create.allowed;

  /** Writes the record. Resolves to the saved record, or null when the server refused it. */
  function save(): Promise<RecordData | null> {
    if (busy.current) return running.current!;
    // a new record is created once, also while its form is still on screen
    if (!record && done.current) return Promise.resolve(null);
    return (running.current = write());
  }
  async function write(): Promise<RecordData | null> {
    if (!allowed) return null;
    busy.current = true;
    waiting.current = false;
    reported.current = false;
    // before the form is disabled, or the field could not take the focus
    if (!(await allChosen(prefix))) {
      busy.current = false;
      return null;
    }
    setPending(true);
    setErrors({ fields: {}, alert: [] });
    setRawErrors({});
    try {
      const sent = savedValues(nodes, latest.current.values, record);
      const result = await writeJSON<RecordData>(
        record ? recordPath(config.endpoint, record.id) : config.endpoint,
        record ? "PATCH" : "POST",
        startData.csrf_token,
        sent,
        intent.current.keyFor(sent),
      );
      intent.current.clear();
      done.current = true;
      latest.current.dirty = false;
      // The answer to a save lacks what only a read computes (tabs, the warning line): those
      // stay as shown until the record is read again, which nobody waits for.
      queryClient.setQueryData<RecordData>(
        ["record", config.endpoint, String(result.id)],
        (shown) => ({ ...shown, ...result }),
      );
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "views",
      });
      return result;
    } catch (error) {
      if (isNetworkError(error)) {
        waiting.current = true;
        return null;
      }
      intent.current.clear(); // refused: what is sent next is a new request
      if (reportError(error, { fields: true }) !== "fields") {
        reported.current = true;
        return null;
      }
      const detail =
        error instanceof WriteError
          ? error.detail
          : plainError(error, "Something went wrong while saving. Try again.");
      setRawErrors(
        detail && typeof detail === "object" && !Array.isArray(detail)
          ? (detail as Record<string, unknown>)
          : {},
      );
      const formatted = formErrors(
        detail,
        new Set(nodes.map((node) => node.field!)),
      );
      for (const node of nodes)
        if (node.input?.type === "lines" && formatted.fields[node.field!])
          formatted.fields[node.field!] = lineErrors(
            (detail as Record<string, unknown>)[node.field!],
            node.input.columns ?? [],
          );
      setErrors(formatted);
      return null;
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return {
    nodes,
    values,
    set: (name: string, value: unknown) => {
      // at once, for a save that was waiting for this value
      latest.current.values = { ...latest.current.values, [name]: value };
      setValues((current) => ({ ...current, [name]: value }));
    },
    errors,
    rawErrors,
    pending,
    dirty,
    allowed: Boolean(allowed),
    prefix,
    busy,
    waiting,
    reported,
    latest,
    save,
    /** Marks the form as finished, so leaving it asks nothing. */
    finish() {
      done.current = true;
      latest.current.dirty = false;
    },
  };
}
export type RecordForm = ReturnType<typeof useRecordForm>;
