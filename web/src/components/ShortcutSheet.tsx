import { lazy, Suspense, useSyncExternalStore } from "react";
import { useShortcut } from "../lib/shortcuts";
import { later } from "../lib/error-routing";

// The dialog loads when first opened, so the first screen does not carry it.
const Dialog = lazy(later(() => import("./ShortcutSheetDialog")));

let shown = false;
const listeners = new Set<() => void>();
const setShown = (value: boolean) => {
  shown = value;
  listeners.forEach((listener) => listener());
};
export const openShortcutSheet = () => setShown(true);

/** Registers `?` and shows the shortcut sheet while it is open. */
export function ShortcutSheet() {
  const open = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => shown,
  );
  useShortcut("sheet", () => setShown(true));
  return open ? (
    <Suspense fallback={null}>
      <Dialog close={() => setShown(false)} />
    </Suspense>
  ) : null;
}
