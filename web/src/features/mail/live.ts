import { signIn } from "../../api/client";

const BUS = "/api/v1/bus";
const FIRST_WAIT = 1_000;
const LONGEST_WAIT = 60_000;

/** Resolves when this tab is in front. */
const front = () =>
  new Promise<void>((resolve) => {
    const look = () => {
      if (document.visibilityState !== "visible") return;
      document.removeEventListener("visibilitychange", look);
      resolve();
    };
    document.addEventListener("visibilitychange", look);
    look();
  });
/** Aborts when the page ends or the tab goes to the back: a browser allows about six connections
 * to one address, so only the tab in front holds one. */
function inFront(page: AbortSignal) {
  const held = new AbortController();
  const drop = () => {
    if (page.aborted || document.visibilityState !== "visible") held.abort();
  };
  document.addEventListener("visibilitychange", drop);
  page.addEventListener("abort", drop);
  return {
    signal: held.signal,
    end: () => {
      document.removeEventListener("visibilitychange", drop);
      page.removeEventListener("abort", drop);
    },
  };
}
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Holds one long poll and calls `changed` when the person's notifications did. It also learns,
 * within about 20 s, that the session is gone, whoever ended it; without the bus (`startData.live`
 * off) the page's own session check is the only one that does. Otherwise it never speaks up:
 * without an answer it asks again, later each time, and the pages read the number themselves. Not
 * through the API client, whose failures would say that SHISO cannot be reached. */
export async function follow(page: AbortSignal, changed: () => void) {
  let at = "";
  let wait = FIRST_WAIT;
  while (!page.aborted) {
    await front();
    if (page.aborted) return;
    const held = inFront(page);
    try {
      const answer = await fetch(`${BUS}?at=${encodeURIComponent(at)}`, {
        credentials: "same-origin",
        headers: { "X-SHISO-Background": "1" },
        signal: held.signal,
      });
      // 401: the session is gone. 403: it is there, two-step sign-in is not set up yet.
      if (answer.status === 401 && !signIn.signingOut) signIn.go(signIn.href());
      if (answer.status === 401 || answer.status === 403) return;
      if (!answer.ok) throw new Error(String(answer.status));
      const next = ((await answer.json()) as { at: string }).at;
      if (next !== at) changed();
      at = next;
      wait = FIRST_WAIT;
    } catch {
      if (held.signal.aborted) continue;
      await sleep(wait);
      wait = Math.min(wait * 2, LONGEST_WAIT);
    } finally {
      held.end();
    }
  }
}
