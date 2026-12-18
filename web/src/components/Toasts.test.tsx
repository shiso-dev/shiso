import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { notify, Toasts } from "./Toasts";
afterEach(() => {
  vi.useRealTimers();
});
it("announces without moving focus, counts down, pauses on hover and focus, and keeps errors", async () => {
  vi.useFakeTimers();
  render(
    <>
      <button>Keep focus</button>
      <Toasts />
    </>,
  );
  const opener = screen.getByRole("button", { name: "Keep focus" });
  opener.focus();
  act(() => notify("Saved test."));
  expect(document.activeElement).toBe(opener);
  expect(screen.getByRole("status").textContent).toBe("Saved test.");
  const stack = screen.getByRole("list", { name: "Notifications" });
  const toast = within(stack).getByText("Saved test.").closest("li")!;
  expect(
    toast.querySelector('[aria-hidden="true"][class*="countdown"]'),
  ).toBeTruthy();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  fireEvent.mouseEnter(toast);
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(within(stack).getByText("Saved test.")).toBeTruthy();
  fireEvent.mouseLeave(toast);
  fireEvent.focus(within(toast).getByRole("button"));
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(within(stack).getByText("Saved test.")).toBeTruthy();
  fireEvent.blur(within(toast).getByRole("button"), { relatedTarget: opener });
  await act(() => vi.advanceTimersByTimeAsync(2001));
  expect(within(stack).queryByText("Saved test.")).toBeNull();
  act(() => notify("Persistent test error.", "error"));
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  expect(screen.getByRole("alert").textContent).toBe("Persistent test error.");
  fireEvent.click(
    screen.getByRole("button", { name: "Dismiss: Persistent test error." }),
  );
  expect(within(stack).queryByText("Persistent test error.")).toBeNull();
});
