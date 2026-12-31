import { useId, useRef, useState, useSyncExternalStore } from "react";
import { ApiError, WriteError, writeJSON } from "../api/client";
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
 * time was typed in the person's own time zone and is sent as an exact moment. */
export function savedValues(
  nodes: ViewNode[],
  values: Record<string, unknown>,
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
        moments.includes(field) ? fromLocalInput(value) : value,
      ]),
  );
}

/** A value as it is compared: a picked reference is text where the record holds a number, and an
 * empty cell of a line is the same as no cell. */
function compared(value: unknown): string {
  return typeof value === "object" && value !== null
    ? JSON.stringify(value, (_, part) => (part === "" ? undefined : part))
    : String(value ?? "");
}

function without<T>(map: Record<string, T>, name: string) {
  if (!(name in map)) return map;
  const rest = { ...map };
  delete rest[name];
  return rest;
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
  // a record that is not saved has no own values of settings, so it neither shows nor sends one
  const nodes = formInputs(metadata.form).filter(
    (node) => record || !node.setting,
  );
  /** What the form's inputs hold of a record, or of a new one. */
  function valuesOf(of?: RecordData): Record<string, unknown> {
    return Object.fromEntries(
      nodes.map((node) => {
        const value =
          of?.[node.field!] ??
          // an empty own value is empty, never an unticked box
          (node.setting ? "" : undefined) ??
          defaults[node.field!] ??
          (of ? undefined : node.input?.default) ??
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
    );
  }
  const [initial] = useState(() => valuesOf(record));
  const [values, setValues] = useState<Record<string, unknown>>(initial);
  /** What the server holds of this form: as it opened, then as it was last saved. */
  const held = useRef<Record<string, unknown>>(initial);
  /** The record as the form opened it: a box holds a moment only to the minute. */
  const opened = useRef(record);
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
  /** Fields of a save that got no answer: the server may hold them, so they are sent until a save
   * is answered, also when the person has taken the change back. */
  const unanswered = useRef(new Set<string>());
  /** The save that is on its way: whoever asks for another gets this one. */
  const running = useRef<Promise<RecordData | null>>(null);
  const prefix = useId();
  /** The page's way to bring a field into view that is not drawn, as in a closed tab. */
  const reveal = useRef<((field: string) => boolean) | null>(null);
  // words a record field has not taken are a change too: they are not left behind silently
  const words = useSyncExternalStore(watchWords, () => holdsWords(prefix));
  /** Of what would be sent, the fields the person changed: compared as sent, so a moment by the
   * moment it is. Never compared with the record as read since: that holds what others saved, and
   * would be written back over it. */
  function changes(now: Record<string, unknown>) {
    const was = savedValues(nodes, held.current);
    return Object.fromEntries(
      Object.entries(savedValues(nodes, now)).filter(
        ([field, value]) =>
          unanswered.current.has(field) ||
          compared(value) !== compared(was[field]),
      ),
    );
  }
  /** What an edit sends: the changes, and what a changed field is judged with, as the form shows
   * it, so the server never takes it from a record the person has not seen. */
  function edit(now: Record<string, unknown>) {
    const changed = changes(now);
    const along = new Set(
      nodes
        .filter((node) => node.field! in changed)
        .flatMap((node) => node.input?.judged_with ?? []),
    );
    const body = Object.fromEntries(
      Object.entries(savedValues(nodes, now)).filter(
        ([field]) => field in changed || along.has(field),
      ),
    );
    // a moment nobody touched goes along with its seconds, as the person was judged to see it
    for (const node of nodes) {
      const field = node.field!;
      const was = opened.current?.[field];
      if (node.input?.type !== "datetime" || !was) continue;
      if (field in body && !(field in changed))
        body[field] = new Date(String(was)).toISOString();
    }
    return { changed, body };
  }
  const dirty =
    !done.current && (words || Object.keys(changes(values)).length > 0);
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
    const now = latest.current.values;
    let changed: Record<string, unknown> = {};
    try {
      // a new record sends everything, an edit only what was changed and what goes along
      let sent: Record<string, unknown>;
      if (record) ({ changed, body: sent } = edit(now));
      else sent = savedValues(nodes, now);
      const result = await writeJSON<RecordData>(
        record ? recordPath(config.endpoint, record.id) : config.endpoint,
        record ? "PATCH" : "POST",
        startData.csrf_token,
        sent,
        intent.current.keyFor(sent),
      );
      intent.current.clear();
      held.current = now;
      unanswered.current.clear();
      done.current = true;
      latest.current.dirty = false;
      // The answer to a save lacks what only a read computes (tabs, the warning line): those
      // stay as shown until the record is read again, which nobody waits for.
      queryClient.setQueryData<RecordData>(
        ["record", config.endpoint, String(record?.id ?? result.id)],
        (shown) => ({ ...shown, ...result }),
      );
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "views",
      });
      return result;
    } catch (error) {
      const offline = isNetworkError(error);
      // a proxy can give up on a save the server has carried out, so 500 and up is no answer
      // either: the fields are sent again, and the same request keeps its key
      if (offline || (error instanceof ApiError && error.status >= 500)) {
        for (const field of Object.keys(changed)) unanswered.current.add(field);
      } else intent.current.clear(); // refused: what is sent next is a new request
      if (offline) {
        waiting.current = true;
        return null;
      }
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
      // as in Odoo, a changed field is no longer marked; the others stay
      setErrors((current) => {
        const fields = without(current.fields, name);
        return fields === current.fields ? current : { ...current, fields };
      });
      setRawErrors((current) => without(current, name));
    },
    errors,
    rawErrors,
    pending,
    dirty,
    allowed: Boolean(allowed),
    prefix,
    reveal,
    busy,
    waiting,
    reported,
    latest,
    save,
    /** For a form that stays open: `of` is what is stored now, and nothing of the person's own is
     * left, neither a change nor a message. */
    show(of: RecordData) {
      const next = valuesOf(of);
      held.current = next;
      done.current = false;
      latest.current = { values: next, dirty: false };
      setValues(next);
      setErrors({ fields: {}, alert: [] });
      setRawErrors({});
    },
    /** Marks the form as finished, so leaving it asks nothing. */
    finish() {
      done.current = true;
      latest.current.dirty = false;
    },
  };
}
export type RecordForm = ReturnType<typeof useRecordForm>;
