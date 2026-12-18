import { useSyncExternalStore } from "react";
import type { components } from "../api/schema";

/** The 500 body and the lookup response (decision 0132, point 6), from the generated schema. */
export type ServerErrorBody = components["schemas"]["ServerError"];

/** What the error dialog shows. `full` is a crash (title "Something went wrong", with technical
 * details when there are any); `message` is a plain refusal from the server, no traceback. */
export interface ErrorDialogInfo {
  kind: "full" | "message";
  title: string;
  message: string;
  errorId?: string;
  /** Label and value pairs under "See technical details" (time, page, request, status, version). */
  facts: { label: string; value: string }[];
  /** The server traceback, or the client stack of a front-end error. */
  trace?: string;
}

export const FULL_TITLE = "Something went wrong";

let current: ErrorDialogInfo | null = null;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((listener) => listener());

/** One dialog at a time: a new error replaces the one on screen, it never stacks (but the same
 * error twice is the same dialog, so a poll that keeps failing does not flicker it). */
export function showErrorDialog(info: ErrorDialogInfo) {
  if (current && JSON.stringify(current) === JSON.stringify(info)) return;
  current = info;
  emit();
}
export function closeErrorDialog() {
  if (!current) return;
  current = null;
  emit();
}
export const currentErrorDialog = () => current;
export function useErrorDialog() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    () => current,
  );
}

/** Everything the dialog knows, as plain text for "Copy details". */
export function detailsText(info: ErrorDialogInfo) {
  return [
    `${info.title}: ${info.message}`,
    info.errorId ? `Error ID: ${info.errorId}` : "",
    ...info.facts.map((fact) => `${fact.label}: ${fact.value}`),
    info.trace ? `\n${info.trace}` : "",
  ]
    .filter(Boolean)
    .join("\n");
}
