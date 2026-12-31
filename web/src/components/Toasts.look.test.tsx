import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { notifyStatus, Toasts } from "./Toasts";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

let minute = 0; // apart, or the next message counts as the same news

it.each([
  ["Failed", "danger", "cross"],
  ["Needs attention", "warning", "warning"],
  ["Succeeded", "success", "check"],
  ["Queued", "neutral", "clock"],
])("has the look of the state %s", (label, tone, icon) => {
  vi.useFakeTimers();
  vi.setSystemTime(Date.now() + 60_000 * ++minute);
  render(<Toasts />);
  act(() => notifyStatus(`Echo is now ${label}.`, { label, tone, icon }));
  const toast = screen
    .getByText(`Echo is now ${label}.`, { selector: "li span" })
    .closest("li")!;
  expect(toast.getAttribute("data-look")).toBe(tone);
});
