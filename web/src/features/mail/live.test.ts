/** The browser's side of the long poll: when it asks again, and when it stays quiet. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { follow } from "./live";

let answers: (() => Promise<Response>)[];
let asked: { url: string; signal: AbortSignal }[];
let page: AbortController;
let seen: DocumentVisibilityState;
const mark = (at: string) => () =>
  Promise.resolve(new Response(JSON.stringify({ at })));
const held = () => () =>
  new Promise<Response>((_, reject) => {
    const { signal } = asked.at(-1)!;
    signal.addEventListener("abort", () => reject(new Error("aborted")));
  });
const show = (state: DocumentVisibilityState) => {
  seen = state;
  document.dispatchEvent(new Event("visibilitychange"));
};

beforeEach(() => {
  vi.useFakeTimers();
  asked = [];
  page = new AbortController();
  seen = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => seen);
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    asked.push({ url, signal: init.signal! });
    return (answers.shift() ?? held())();
  });
});
afterEach(() => {
  page.abort();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
const settle = () => vi.advanceTimersByTimeAsync(0);

it("sends back the last mark and speaks only when it is another", async () => {
  answers = [mark("a"), mark("a"), mark("b")];
  const changed = vi.fn();
  void follow(page.signal, changed);
  await settle();
  expect(asked.map(({ url }) => url)).toEqual([
    "/api/v1/bus?at=",
    "/api/v1/bus?at=a",
    "/api/v1/bus?at=a",
    "/api/v1/bus?at=b",
  ]);
  expect(changed).toHaveBeenCalledTimes(2);
});

it("asks later and later while nobody answers, at most a minute apart", async () => {
  answers = Array.from(
    { length: 9 },
    () => () => Promise.reject(new Error("down")),
  );
  void follow(page.signal, vi.fn());
  await settle();
  for (const [index, seconds] of [1, 2, 4, 8, 16, 32, 60, 60].entries()) {
    expect(asked).toHaveLength(index + 1);
    await vi.advanceTimersByTimeAsync(seconds * 1000 - 1);
    expect(asked).toHaveLength(index + 1);
    await vi.advanceTimersByTimeAsync(1);
  }
  expect(asked).toHaveLength(9);
});

it("holds nothing in a tab at the back, and asks at once when it is in front", async () => {
  answers = [];
  void follow(page.signal, vi.fn());
  await settle();
  show("hidden");
  await settle();
  expect(asked[0].signal.aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(120_000);
  expect(asked).toHaveLength(1);
  show("visible");
  await settle();
  expect(asked).toHaveLength(2);
});

it("stops when the session ended", async () => {
  answers = [() => Promise.resolve(new Response("{}", { status: 401 }))];
  void follow(page.signal, vi.fn());
  await vi.advanceTimersByTimeAsync(300_000);
  expect(asked).toHaveLength(1);
});
