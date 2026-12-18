import { QueryClient } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Toasts } from "./Toasts";
import { dismiss, getNotifications } from "../lib/notifications";
import { undoable } from "../lib/undo";
import { reportError } from "../lib/error-routing";

vi.mock("../lib/error-routing", () => ({ reportError: vi.fn() }));

const key = ["items"];
const without = (current: number[]) => current.filter((n) => n !== 2);
let client: QueryClient;
beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient();
  client.setQueryData(key, [1, 2, 3]);
  render(<Toasts />);
});
afterEach(() => {
  getNotifications().items.forEach((item) => dismiss(item.id));
  vi.useRealTimers();
  vi.clearAllMocks();
});
const remove = (send: () => Promise<unknown>) =>
  undoable<number[], unknown>(client, key, {
    message: "Item 2 removed.",
    apply: without,
    send,
  });

it("shows the change at once and sends nothing when Undo is pressed", async () => {
  const send = vi.fn().mockResolvedValue({});
  const done = remove(send);
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(client.getQueryData(key)).toEqual([1, 3]);
  act(() => screen.getByRole("button", { name: "Undo" }).click());
  expect(await done).toBe(false);
  expect(client.getQueryData(key)).toEqual([1, 2, 3]);
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(send).not.toHaveBeenCalled();
  expect(reportError).not.toHaveBeenCalled();
});

it("sends when the toast runs out, and not before", async () => {
  const send = vi.fn().mockResolvedValue({});
  const done = remove(send);
  await act(() => vi.advanceTimersByTimeAsync(5900));
  expect(send).not.toHaveBeenCalled();
  await act(() => vi.advanceTimersByTimeAsync(200));
  expect(await done).toBe(true);
  expect(send).toHaveBeenCalledTimes(1);
  expect(client.getQueryData(key)).toEqual([1, 3]);
});

it("sends when the page is hidden, so a closing tab does not drop the change", async () => {
  const send = vi.fn().mockResolvedValue({});
  const done = remove(send);
  await act(() => vi.advanceTimersByTimeAsync(0));
  act(() => {
    window.dispatchEvent(new Event("pagehide"));
  });
  expect(await done).toBe(true);
  expect(send).toHaveBeenCalledTimes(1);
  // A page restored from the back-forward cache shows no Undo for a change already sent.
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
});

it("puts the item back and reports when the send is refused", async () => {
  const send = vi.fn().mockRejectedValue(new Error("refused"));
  const done = remove(send);
  await act(() => vi.advanceTimersByTimeAsync(6100));
  expect(await done).toBe(false);
  expect(client.getQueryData(key)).toEqual([1, 2, 3]);
  expect(reportError).toHaveBeenCalledTimes(1);
});
