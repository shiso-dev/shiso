import { afterEach, expect, it, vi } from "vitest";
import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { copyText } from "../lib/copy";
import {
  closeErrorDialog,
  detailsText,
  showErrorDialog,
} from "../lib/error-dialog";
import { dismiss, getNotifications, notify } from "../lib/notifications";
import { useDismissOutside } from "../lib/use-dismiss-outside";
import { ErrorDialogHost } from "./ErrorDialog";
import { Toasts } from "./Toasts";

afterEach(() => {
  act(closeErrorDialog);
  act(() => getNotifications().items.forEach((item) => dismiss(item.id)));
  document.body.innerHTML = "";
});

const messages = () => getNotifications().items.map((item) => item.message);
const refused = () =>
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
function shownValue() {
  const code = document.body.appendChild(document.createElement("code"));
  code.textContent = "value";
  return code;
}

it("says one copy message at a time, about the latest attempt", async () => {
  userEvent.setup();
  refused();
  await copyText("a", shownValue(), "command");
  await copyText("b", shownValue(), "token");
  expect(messages()).toEqual([
    "Could not copy. The token is selected, copy it from there.",
  ]);
});

it("takes the message away with the value it speaks about", async () => {
  userEvent.setup();
  refused();
  const code = shownValue();
  await copyText("a", code, "link");
  notify("Another failure.", "error");
  code.remove();
  await waitFor(() => expect(messages()).toEqual(["Another failure."]));
});

it("takes the message away when the value is selected no more", async () => {
  userEvent.setup();
  refused();
  await copyText("a", shownValue(), "link");
  window.getSelection()!.removeAllRanges();
  document.dispatchEvent(new Event("selectionchange"));
  await waitFor(() => expect(messages()).toEqual([]));
});

it("keeps the message while the keyboard is on it", async () => {
  userEvent.setup();
  refused();
  render(<Toasts />);
  await act(async () => void (await copyText("a", shownValue(), "link")));
  act(() => screen.getByRole("button", { name: /Dismiss/ }).focus());
  window.getSelection()!.removeAllRanges();
  document.dispatchEvent(new Event("selectionchange"));
  expect(messages()).toHaveLength(1);
});

it("goes with F6 to the newest message first, to each one, and back", async () => {
  const user = userEvent.setup();
  render(
    <>
      <button type="button">Here</button>
      <Toasts />
    </>,
  );
  const here = screen.getByRole("button", { name: "Here" });
  here.focus();
  act(() => notify("Sign-in reset."));
  act(() => notify("It failed.", "error"));
  const cross = (name: string) =>
    screen.getByRole("button", { name: `Dismiss: ${name}` });
  await user.keyboard("{F6}");
  expect(document.activeElement).toBe(cross("It failed."));
  await user.keyboard("{F6}");
  expect(document.activeElement).toBe(cross("Sign-in reset."));
  await user.keyboard("{F6}");
  expect(document.activeElement).toBe(here);
});

it("keeps a panel open when a message is pressed", async () => {
  const user = userEvent.setup();
  const closed = vi.fn();
  render(<Toasts />);
  const panel = document.body.appendChild(document.createElement("div"));
  renderHook(() => useDismissOutside([{ current: panel }], closed));
  act(() => notify("It failed.", "error"));
  await user.click(screen.getByRole("button", { name: /Dismiss/ }));
  expect(closed).not.toHaveBeenCalled();
});

it("selects what a copy of the error would have held", async () => {
  const user = userEvent.setup();
  refused();
  render(<ErrorDialogHost />);
  const info = {
    kind: "full" as const,
    title: "Something went wrong",
    message: "It broke.",
    errorId: "abc123",
    facts: [{ label: "Path", value: "/api/v1/things" }],
    trace: "Traceback line",
  };
  act(() => showErrorDialog(info));
  await user.click(screen.getByRole("button", { name: "Copy details" }));
  await waitFor(() => expect(messages()).toHaveLength(1));
  expect(window.getSelection()!.toString()).toBe(detailsText(info));
});
