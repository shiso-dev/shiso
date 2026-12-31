import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useBlocker } from "@tanstack/react-router";
import { useLeaving } from "../../lib/use-page-location";
import { useRecordForm, type RecordForm } from "../../lib/use-record-form";
import { onRecovered } from "../../api/connection";
import { holdUnsaved, useBeforeUnload } from "../../lib/unsaved";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
} from "../../lib/view-types";
import { useRecordFrameHost } from "../PageFrame";
import { notify } from "../Toasts";
import { ShortcutButton } from "../ui/ShortcutButton";
import { useShortcut } from "../../lib/shortcuts";
import { Button } from "../ui/Button";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { GROUP_RECORD, usePageCommands } from "../../lib/commands";
import styles from "./Views.module.css";
import { ErrorSummary, useFocusProblems } from "./FormErrors";

/** Escape belongs to an open picker, menu or dialog before it belongs to the form. */
function ownedByWidget(event: KeyboardEvent) {
  const target = event.target instanceof Element ? event.target : null;
  return (
    event.defaultPrevented ||
    Boolean(
      target?.closest(
        '[aria-expanded="true"], [role="listbox"], [role="menu"], [role="dialog"]',
      ),
    ) ||
    Boolean(document.querySelector('[role="dialog"]'))
  );
}

type Answer = "save" | "stay" | "discard";

/** Asked on leaving a form that does not save by itself. */
function LeaveQuestion({ answer }: { answer: (answer: Answer) => void }) {
  const stay = () => answer("stay");
  return (
    <DialogShell close={stay} layered={false}>
      <DialogHeader title="Unsaved changes" close={stay} />
      <DialogBody>
        <p>
          These values count for all clients without a value of their own. Save
          them before you leave?
        </p>
      </DialogBody>
      <DialogFooter>
        <Button kind="primary" onPress={() => answer("save")}>
          Save
        </Button>
        <Button onPress={stay}>Stay</Button>
        <Button onPress={() => answer("discard")}>Discard</Button>
      </DialogFooter>
    </DialogShell>
  );
}

/** The record's own form made editable in place (decision 0122). It owns the values, the Save and
 * Discard icons, auto save on leaving inside the app and the prompt on closing the tab. The
 * declared form draws the fields through `children`. */
export function RecordFormHost({
  config,
  metadata,
  record,
  defaults,
  released,
  saved,
  discard,
  startOver,
  emptied,
  stays = false,
  children,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  record?: RecordData;
  defaults?: Record<string, unknown>;
  released?: { current: boolean };
  saved: (record: RecordData) => void;
  discard: () => void;
  /** New, pressed on a new record: the host sets what it does. */
  startOver?: { current: () => void };
  /** What was typed is saved: an empty new record takes its place. */
  emptied?: () => void;
  /** The page of values that count for everybody, which stays open: Save and Discard work on it,
   * and leaving with changes asks in place of saving by itself. */
  stays?: boolean;
  children: (form: RecordForm) => ReactNode;
}) {
  const state = useRecordForm({ config, metadata, record, defaults });
  // A new record's form stays busy after its Save, until the new page replaces it.
  const [made, setMade] = useState(false);
  // It takes no input either while a clicked page loads: what is typed then would be lost with it.
  const leaving = useLeaving();
  const form = made || leaving ? { ...state, pending: true } : state;
  const host = useRecordFrameHost("buttons");
  const root = useRef<HTMLFormElement>(null);
  const creating = !record;
  /** The number of the last click that left the record. */
  const clicks = useRef(0);
  /** That click waits for the save and then goes there, so the save does not go anywhere itself. */
  const going = useRef(false);
  async function commit() {
    if (form.busy.current || (stays && !form.latest.current.dirty)) return;
    const result = await form.save();
    if (result && stays) form.show(result);
    if (result && !record) setMade(true);
    if (result && !going.current) saved(result);
  }
  function leave() {
    if (form.busy.current || made) return;
    if (stays) return form.show(record!);
    form.finish();
    discard();
  }
  const [asking, setAsking] = useState(false);
  const answer = useRef<((answer: Answer) => void) | null>(null);
  /** True keeps the person on the page. */
  async function ask() {
    if (answer.current) return true; // the question is already there
    if (!form.busy.current && !form.latest.current.dirty) return false;
    const chosen = await new Promise<Answer>((resolve) => {
      answer.current = resolve;
      setAsking(true);
    });
    answer.current = null;
    setAsking(false);
    if (chosen === "discard") form.show(record!);
    if (chosen !== "save") return chosen === "stay";
    const result = await form.save();
    if (result) {
      form.show(result);
      saved(result);
    }
    return !result;
  }
  // Auto save: leaving a changed record inside the app saves it first and continues only when
  // the server accepts it; the record stays on screen, with its messages, otherwise.
  const guard = useRef<
    (args: {
      current: { pathname: string; search: unknown };
      next: { pathname: string; search: unknown };
    }) => Promise<boolean>
  >(async () => false);
  guard.current = async ({ current, next }) => {
    if (
      current.pathname === next.pathname &&
      JSON.stringify(current.search) === JSON.stringify(next.search)
    )
      return false;
    if (released?.current) return false;
    if (stays) return ask();
    const click = ++clicks.current;
    if (!form.busy.current && !form.latest.current.dirty) return false;
    going.current = true;
    const result = await form.save();
    if (click !== clicks.current) return true; // a later click counts
    going.current = false;
    if (result) return false;
    // No answer is not a refusal: the changes are kept, and the connection banner says so.
    if (form.waiting.current || form.reported.current) return true;
    notify(
      "Could not save your changes. Review the highlighted fields.",
      "error",
    );
    return true;
  };
  const stableGuard = useRef((args: Parameters<typeof guard.current>[0]) =>
    guard.current(args),
  );
  useBlocker({
    shouldBlockFn: stableGuard.current,
    enableBeforeUnload: false,
  });
  // As while editing, New saves first (decision 0122); a record not typed in is already empty.
  if (startOver)
    startOver.current = async () => {
      if (!form.latest.current.dirty || form.busy.current) return;
      if (await form.save()) emptied?.();
    };
  const keys = useRef({ commit, leave });
  keys.current = { commit, leave };
  useBeforeUnload(() => form.latest.current.dirty);
  const savable = (form.dirty || creating) && !form.pending;
  usePageCommands(
    form.dirty || creating
      ? [
          {
            id: "save",
            group: GROUP_RECORD,
            label: "Save changes",
            shortcut: "save",
            run: () => void keys.current.commit(),
          },
        ]
      : [],
  );
  useShortcut("save", (event) => {
    event.preventDefault();
    void keys.current.commit();
  });
  // Escape loses nothing that was typed, as in Odoo: it ends only an edit that changed nothing,
  // and otherwise leaves the field (or the line of a table).
  useShortcut("leave", (event) => {
    if (ownedByWidget(event)) return;
    if (!form.latest.current.dirty) keys.current.leave();
    else if (event.target instanceof HTMLElement) event.target.blur();
  });
  useEffect(() => (form.dirty ? holdUnsaved() : undefined), [form.dirty]);
  // Changes kept while the server could not be reached are saved when it can be again.
  useEffect(
    () =>
      onRecovered(() => {
        if (form.waiting.current && !form.busy.current)
          void keys.current.commit();
      }),
    [form.waiting, form.busy],
  );
  useFocusProblems(root, form, !stays && (creating || "unless typing"));
  // Save and Discard stand where Edit stood (decisions 0122, 0223).
  const buttons = (
    <div className={styles.actions}>
      <div className={styles.action}>
        <ShortcutButton
          kind="primary"
          shortcut="save"
          aria-label="Save changes"
          aria-disabled={!savable}
          onPress={() => savable && void commit()}
        >
          Save
        </ShortcutButton>
      </div>
      <div className={styles.action}>
        <button
          type="button"
          className={styles.button}
          aria-label="Discard changes"
          aria-disabled={stays ? !savable : form.pending}
          onClick={leave}
        >
          Discard
        </button>
      </div>
    </div>
  );
  return (
    <form
      ref={root}
      noValidate
      aria-busy={form.pending}
      onSubmit={(event) => {
        event.preventDefault();
        void commit();
      }}
    >
      {form.allowed && (host ? createPortal(buttons, host, "save") : buttons)}
      {!form.allowed && (
        <div role="alert" className={styles.notice}>
          <p>
            {record?.actions?.edit?.reason ??
              (record ? undefined : metadata.create.reason) ??
              "This form is not available for editing."}
          </p>
          <button type="button" className={styles.button} onClick={leave}>
            Cancel
          </button>
        </div>
      )}
      <ErrorSummary form={form} alertOnly={stays} />
      {children(form)}
      {asking && (
        <LeaveQuestion answer={(chosen) => answer.current?.(chosen)} />
      )}
    </form>
  );
}
