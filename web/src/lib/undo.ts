import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { Cancelled, optimistic } from "./optimistic";
import { notifyUndo } from "./notifications";
import { UNDO_MS } from "./limits";

/** A reversible removal without a confirmation dialog (U5r3b). The change shows at once
 * (`optimistic`), an undo toast opens, and the request is sent when the toast ends; Undo cancels
 * it, so nothing was ever sent. Closing the page sends it (`pagehide` commits every open undo
 * toast), so a change the person saw is not lost. A refusal at send time rolls back and goes
 * through `reportError`, as for any optimistic change. Resolves true when the change was sent
 * and accepted. */
export function undoable<T, R>(
  client: QueryClient,
  key: QueryKey,
  change: {
    message: string;
    apply: (current: T) => T;
    send: () => Promise<R>;
    settle?: (result: R) => T;
    ms?: number;
  },
): Promise<boolean> {
  let decide!: (send: boolean) => void;
  const decision = new Promise<boolean>((resolve) => (decide = resolve));
  notifyUndo(change.message, {
    undo: () => decide(false),
    commit: () => decide(true),
    ms: change.ms ?? UNDO_MS,
  });
  return optimistic<T, R>(client, key, {
    apply: change.apply,
    settle: change.settle,
    send: async () => {
      if (!(await decision)) throw new Cancelled();
      return change.send();
    },
  });
}
