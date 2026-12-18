import { newIntentKey } from "../api/client";

/** One Idempotency-Key per user intent (decision 0133). `keyFor(body)` returns a new key for a new
 * request and the same key while the same request is being retried (a save kept while offline);
 * `clear()` ends the intent once it is saved or refused, so the next save is a new one. A changed
 * body is a new intent too: the server would answer the old key with 409. */
export function createIntent() {
  let current: { key: string; body: string } | null = null;
  return {
    keyFor(body: unknown) {
      const text = JSON.stringify(body ?? null);
      if (current?.body !== text) current = { key: newIntentKey(), body: text };
      return current.key;
    },
    clear() {
      current = null;
    },
  };
}
