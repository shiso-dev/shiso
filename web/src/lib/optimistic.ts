import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { reportError } from "./error-routing";

/** The one pattern for a change that shows at once and is sent after (U5r3a). For a key the cache
 * holds the last confirmed value (`base`) and the changes still in flight (`ops`); what the page
 * sees is `base` with every pending change applied in order. So:
 * - the change shows now, after in-flight reads of that key are cancelled (they would write old data over it);
 * - on success the server's answer becomes the new base (`settle`), or the change itself does;
 * - on failure only this change is taken out: a second change made while this one was in flight
 *   stays, and the error goes through `reportError` (a refusal or a crash opens the dialog, a
 *   network failure shows the connection banner and nothing else). Writes are not queued. */
/** Thrown from `send` when the person changed their mind before anything was sent (an undone
 * change): the change is taken out and nothing is reported. */
export class Cancelled extends Error {}

interface Slot<T> {
  base: T | undefined;
  ops: ((value: T) => T)[];
}
const slots = new WeakMap<QueryClient, Map<string, Slot<unknown>>>();

export async function optimistic<T, R>(
  client: QueryClient,
  key: QueryKey,
  change: {
    apply: (current: T) => T;
    send: () => Promise<R>;
    /** The cache value after success; defaults to the change applied to the confirmed value. */
    settle?: (result: R) => T;
  },
): Promise<boolean> {
  const all = slots.get(client) ?? new Map<string, Slot<unknown>>();
  slots.set(client, all);
  const id = JSON.stringify(key);
  const slot = (all.get(id) ?? {
    base: undefined,
    ops: [],
  }) as unknown as Slot<T>;
  // Registered before the await, so a second change started in the same tick joins this slot.
  all.set(id, slot as unknown as Slot<unknown>);
  await client.cancelQueries({ queryKey: key });
  if (!slot.ops.length) slot.base = client.getQueryData<T>(key);
  const show = () => {
    if (slot.base !== undefined)
      client.setQueryData(
        key,
        slot.ops.reduce<T>((value, op) => op(value), slot.base as T),
      );
  };
  const finish = () => {
    slot.ops.splice(slot.ops.indexOf(change.apply), 1);
    if (!slot.ops.length) all.delete(id);
  };
  slot.ops.push(change.apply);
  show();
  try {
    const result = await change.send();
    if (slot.base !== undefined || change.settle)
      slot.base = change.settle
        ? change.settle(result)
        : change.apply(slot.base as T);
    finish();
    show();
    return true;
  } catch (error) {
    finish();
    show();
    if (!(error instanceof Cancelled)) reportError(error);
    return false;
  }
}
