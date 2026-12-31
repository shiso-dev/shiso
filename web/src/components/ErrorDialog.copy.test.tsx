import { afterEach, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ErrorDialogHost } from "./ErrorDialog";
import { closeErrorDialog, showErrorDialog } from "../lib/error-dialog";
import { dismiss, getNotifications } from "../lib/notifications";

afterEach(() => {
  act(closeErrorDialog);
  getNotifications().items.forEach((item) => dismiss(item.id));
});

it("shows and selects the details it could not copy", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
  render(<ErrorDialogHost />);
  act(() =>
    showErrorDialog({
      kind: "full",
      title: "Something went wrong",
      message: "It broke.",
      facts: [{ label: "Path", value: "/api/v1/things" }],
    }),
  );
  await user.click(screen.getByRole("button", { name: "Copy details" }));
  await waitFor(() =>
    expect(getNotifications().items.map((item) => item.message)).toEqual([
      "Could not copy. The details are selected, copy them from there.",
    ]),
  );
  expect(screen.getByRole("group", { name: "Technical details" }).hidden).toBe(
    false,
  );
  expect(window.getSelection()!.toString()).toContain("/api/v1/things");
});
