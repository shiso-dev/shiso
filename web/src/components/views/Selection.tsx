import {
  lazy,
  Suspense,
  useEffect,
  useState,
  type ComponentType,
  type LazyExoticComponent,
} from "react";
import { useLocation } from "@tanstack/react-router";
import { registry } from "../../lib/registry";
import type { RecordData } from "../../lib/view-types";
import styles from "./Views.module.css";

/** The rows ticked in a list that declares a bulk action; `action` is the row action each of
 * them must allow. The rows keep their data, so a selection can span pages and groups. */
export interface Selection {
  rows: Map<string, RecordData>;
  set: (rows: Map<string, RecordData>) => void;
  action: string;
}
export function useSelection(action = ""): Selection | undefined {
  const [rows, set] = useState(new Map<string, RecordData>());
  const { searchStr } = useLocation();
  // A new search, filter, sort or grouping starts again.
  useEffect(() => set(new Map()), [searchStr]);
  return action ? { rows, set, action } : undefined;
}

/** The dialog a bulk action opens, by the action's key. */
export const bulkActions =
  registry.category<
    LazyExoticComponent<
      ComponentType<{ rows: RecordData[]; close: () => void; done: () => void }>
    >
  >("bulk_actions");
bulkActions.add(
  "adopt",
  lazy(() => import("./AdoptDialog")),
);

export function SelectionBar({
  selection,
  label,
}: {
  selection?: Selection;
  label: string;
}) {
  const [open, setOpen] = useState(false);
  if (!selection || (selection.rows.size === 0 && !open)) return null;
  const Dialog = bulkActions.get(selection.action);
  const rows = [...selection.rows.values()];
  const clear = () => selection.set(new Map());
  return (
    <>
      <div className={styles.selectionBar} role="status">
        <span>{rows.length} selected</span>
        <button
          type="button"
          className={styles.button}
          data-kind="primary"
          onClick={() => setOpen(true)}
        >
          {label}
        </button>
        <button type="button" className={styles.button} onClick={clear}>
          Clear
        </button>
      </div>
      {open && Dialog && (
        <Suspense fallback={<p role="status">Loading…</p>}>
          <Dialog
            rows={rows}
            close={() => setOpen(false)}
            done={() => {
              setOpen(false);
              clear();
            }}
          />
        </Suspense>
      )}
    </>
  );
}
