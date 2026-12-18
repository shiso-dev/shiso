import { afterEach, expect, it, vi } from "vitest";
import {
  isNetworkError,
  NetworkError,
  OFFLINE_MESSAGE,
  onRecovered,
  plainError,
  reachable,
  reportOffline,
  reportOnline,
} from "./connection";

afterEach(() => reportOnline());

it("a fetch with no answer becomes the one plain error, never the browser's text", async () => {
  const failure = reachable(() =>
    Promise.reject(new TypeError("Failed to fetch")),
  );
  await expect(failure).rejects.toBeInstanceOf(NetworkError);
  await failure.catch((error: Error) => {
    expect(error.message).toBe(OFFLINE_MESSAGE);
    expect(error.message).not.toMatch(/fetch/i);
  });
});

it("plainError never shows exception text", () => {
  expect(plainError(new TypeError("Failed to fetch"), "x")).toBe(
    OFFLINE_MESSAGE,
  );
  expect(plainError(new Error("boom: internal"), "Try again.")).toBe(
    "Try again.",
  );
  expect(isNetworkError(new Error("boom"))).toBe(false);
});

it("coming back runs the recovery callbacks once", () => {
  const recovered = vi.fn();
  const stop = onRecovered(recovered);
  reportOffline();
  reportOffline();
  expect(recovered).not.toHaveBeenCalled();
  reportOnline();
  reportOnline();
  expect(recovered).toHaveBeenCalledTimes(1);
  stop();
});
