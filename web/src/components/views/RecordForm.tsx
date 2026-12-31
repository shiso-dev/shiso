import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useBlocker } from "@tanstack/react-router";
import { useLeaving } from "../../lib/use-page-location";
import { useRecordForm, type RecordForm } from "../../lib/use-record-form";
import { onRecovered } from "../../api/connection";
import { holdUnsaved } from "../../lib/unsaved";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
} from "../../lib/view-types";
import { useRecordFrameHost } from "../PageFrame";
import { notify } from "../Toasts";
import { Icon } from "./Icon";
import { ShortcutButton } from "../ui/ShortcutButton";
import { useShortcut } from "../../lib/shortcuts";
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
  children,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  record?: RecordData;
  defaults?: Record<string, unknown>;
  released?: { current: boolean };
  saved: (record: RecordData) => void;
  discard: () => void;
  children: (form: RecordForm) => ReactNode;
}) {
  const state = useRecordForm({ config, metadata, record, defaults });
  // A new record's form stays busy after its Save, until the new page replaces it.
  const [made, setMade] = useState(false);
  // It takes no input either while a clicked page loads: what is typed then would be lost with it.
  const leaving = useLeaving();
  const form = made || leaving ? { ...state, pending: true } : state;
  const host = useRecordFrameHost("save");
  const root = useRef<HTMLFormElement>(null);
  const creating = !record;
  /** The number of the last click that left the record. */
  const clicks = useRef(0);
  /** That click waits for the save and then goes there, so the save does not go anywhere itself. */
  const going = useRef(false);
  async function commit() {
    if (form.busy.current) return;
    const result = await form.save();
    if (result && !record) setMade(true);
    if (result && !going.current) saved(result);
  }
  function leave() {
    if (form.busy.current || made) return;
    form.finish();
    discard();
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
  const keys = useRef({ commit, leave });
  keys.current = { commit, leave };
  useEffect(() => {
    function beforeUnload(event: BeforeUnloadEvent) {
      if (form.latest.current.dirty) {
        event.preventDefault();
        event.returnValue = "";
      }
    }
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [form.latest]);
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
  useShortcut("leave", (event) => {
    if (!ownedByWidget(event)) keys.current.leave();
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
  useFocusProblems(root, form, creating || "unless typing");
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
      {host &&
        form.allowed &&
        createPortal(
          <div className={styles.saveIcons}>
            {(form.dirty || creating || made || state.pending) && (
              <ShortcutButton
                iconOnly
                icon="upload"
                shortcut="save"
                aria-disabled={form.pending}
                onPress={() => void commit()}
              >
                Save changes
              </ShortcutButton>
            )}
            {/* Discard shows from the start of editing: an unchanged edit needs a way back. */}
            <button
              type="button"
              className={styles.iconButton}
              aria-label="Discard changes"
              title="Discard changes"
              aria-disabled={form.pending}
              onClick={leave}
            >
              <Icon name="undo" />
            </button>
          </div>,
          host,
        )}
      {!form.allowed && (
        <div role="alert" className={styles.notice}>
          <p>
            {record?.actions?.edit?.reason ??
              metadata.create.reason ??
              "This form is not available for editing."}
          </p>
          <button type="button" className={styles.button} onClick={leave}>
            Cancel
          </button>
        </div>
      )}
      <ErrorSummary form={form} />
      {children(form)}
    </form>
  );
}
