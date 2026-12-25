import { useSyncExternalStore } from "react";

/** The one sentence for "the server cannot be reached", shown wherever a network failure is. */
export const OFFLINE_MESSAGE = "Can't reach SHISO right now.";

/** A request that got no response at all (the browser's TypeError, an offline device). Every
 * request in the app goes through api/client.ts, which turns that raw error into this one, so no
 * "Failed to fetch" ever reaches the screen (decision 0130). */
export class NetworkError extends Error {
  constructor() {
    super(OFFLINE_MESSAGE);
    this.name = "NetworkError";
  }
}
export const isNetworkError = (error: unknown): boolean =>
  error instanceof NetworkError || error instanceof TypeError;

/** What the person is told about a failure: the plain sentence, never exception text. */
export function plainError(error: unknown, fallback: string) {
  if (isNetworkError(error)) return OFFLINE_MESSAGE;
  return error instanceof Error && "status" in error ? error.message : fallback;
}

/** One connection state for the whole app: the server is reachable or it is not. The shell
 * shows a single banner while it is not, and blocks keep their last data. */
let offline = false;
let lastGood = Date.now();
const listeners = new Set<() => void>();
const recovered = new Set<() => void>();

export function reportOffline() {
  if (offline) return;
  offline = true;
  listeners.forEach((listener) => listener());
}
export function reportOnline() {
  lastGood = Date.now();
  if (!offline) return;
  offline = false;
  listeners.forEach((listener) => listener());
  recovered.forEach((callback) => callback());
}
/** Run `callback` each time the connection comes back (a form saves its kept changes). */
export function onRecovered(callback: () => void) {
  recovered.add(callback);
  return () => void recovered.delete(callback);
}
export const lastGoodTime = () => new Date(lastGood);
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}
export function useOffline() {
  return useSyncExternalStore(subscribe, () => offline);
}

/** How many presses wait for the connection before their part of the page can open. */
let held = 0;
export function hold<T>(wait: Promise<T>): Promise<T> {
  const count = (by: number) => {
    held += by;
    listeners.forEach((listener) => listener());
  };
  count(1);
  return wait.finally(() => count(-1));
}
export const useHeld = () => useSyncExternalStore(subscribe, () => held > 0);

/** Is the server answering? Its health page is public, so this works signed in or not. */
export async function probe() {
  try {
    const response = await fetch("/healthz", { cache: "no-store" });
    if (!response.ok) return false;
    reportOnline();
    return true;
  } catch {
    return false;
  }
}

/** A fetch that reports whether the server answered (for api/client.ts). */
export async function reachable(
  call: () => Promise<Response>,
): Promise<Response> {
  try {
    const response = await call();
    reportOnline();
    return response;
  } catch {
    reportOffline();
    throw new NetworkError();
  }
}
