import { UNDO_MS } from "./limits";
import type { Look } from "./view-types";
export type Kind = "success" | "warning" | "error";
export interface Toast {
  id: number;
  message: string;
  kind: Kind;
  /** An undo toast (U5r3b): Undo calls `undo`; any other end (timeout, swipe, close) calls
   * `commit`. Exactly one of them runs, once. */
  undo?: { run: () => void; commit: () => void; ms: number };
  link?: ToastLink;
  /** A message about a change of state looks as that state does. */
  look?: Look;
}
/** Where a message leads: the record it is about. `label` names it in the breadcrumbs. */
export interface ToastLink {
  to: string;
  label: string;
  words: string;
}
let state = {
  items: [] as Toast[],
  polite: { id: 0, message: "" },
  error: { id: 0, message: "" },
};
let serial = 0;
const listeners = new Set<() => void>();
export const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};
export const getNotifications = () => state;
function emit() {
  listeners.forEach((listener) => listener());
}
let lastAt = -Infinity;
/** A status change the person just caused already has its own message: say it once.
 * shortcut: any toast in the last 5 s hides the next status toast, so another person's change in
 * that window is not announced (the page still shows it); match on the changed record if that matters. */
export function notifyStatus(message: string, look?: Look) {
  if (Date.now() - lastAt > ACTED_MS)
    notify(message, "success", undefined, look);
}
const ACTED_MS = 5000;
export function notify(
  message: string,
  kind: Kind = "success",
  link?: ToastLink,
  look?: Look,
) {
  if (!message) return 0;
  lastAt = Date.now();
  const item = { id: ++serial, message, kind, link, look };
  state = {
    ...state,
    items: [...state.items, item],
    [kind === "error" ? "error" : "polite"]: { id: item.id, message },
  };
  emit();
  return item.id;
}
export function announce(message: string) {
  state = { ...state, polite: { id: ++serial, message } };
  emit();
}
/** A toast with an Undo button. `commit` runs when the toast ends any way but Undo, and also
 * when the page is hidden (a closing tab must not drop the change). */
export function notifyUndo(
  message: string,
  {
    undo,
    commit = () => {},
    ms = UNDO_MS,
  }: { undo: () => void; commit?: () => void; ms?: number },
) {
  const item: Toast = {
    id: ++serial,
    message,
    kind: "success",
    undo: { run: undo, commit, ms },
  };
  lastAt = Date.now();
  state = {
    ...state,
    items: [...state.items, item],
    polite: { id: item.id, message },
  };
  emit();
  return item.id;
}
export function undoToast(id: number) {
  const item = state.items.find((entry) => entry.id === id);
  if (!item?.undo) return;
  const { run } = item.undo;
  item.undo = undefined;
  remove(id);
  run();
}
/** Sends every change that still waits for its undo. */
export function commitUndos() {
  // Dismissed, not only committed: a page restored from the back-forward cache must not show
  // an Undo for a change that was already sent.
  for (const item of state.items) if (item.undo) dismiss(item.id);
}
if (typeof window !== "undefined")
  window.addEventListener("pagehide", commitUndos);
export function dismiss(id: number) {
  const item = state.items.find((entry) => entry.id === id);
  const commit = item?.undo?.commit;
  if (item) item.undo = undefined;
  remove(id);
  commit?.();
}
function remove(id: number) {
  state = {
    ...state,
    items: state.items.filter((item) => item.id !== id),
    error: state.error.id === id ? { id: 0, message: "" } : state.error,
  };
  emit();
}
