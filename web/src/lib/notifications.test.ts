import { afterEach, expect, it, vi } from "vitest";
import { getNotifications, notify, notifyStatus } from "./notifications";

afterEach(() => vi.useRealTimers());

it("says a status change once when the person's own action just reported it", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-12T10:00:00Z"));
  const before = getNotifications().items.length;
  notify("Operation rejected.");
  notifyStatus("Echo is now Rejected.");
  expect(getNotifications().items.length).toBe(before + 1);
  vi.setSystemTime(new Date("2026-11-12T10:01:00Z"));
  notifyStatus("Echo is now Queued.");
  expect(getNotifications().items.at(-1)?.message).toBe("Echo is now Queued.");
});
