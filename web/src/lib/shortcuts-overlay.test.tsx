import { renderHook } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { useShortcut } from "./shortcuts";

test("inside an open dialog Ctrl K is heard and Escape is left to the dialog", () => {
  const search = vi.fn();
  const back = vi.fn();
  renderHook(() => {
    useShortcut("commands", search);
    useShortcut("previous", back);
  });
  const dialog = document.body.appendChild(document.createElement("div"));
  dialog.setAttribute("role", "dialog");
  const press = (init: KeyboardEventInit) =>
    dialog.dispatchEvent(
      new KeyboardEvent("keydown", { ...init, bubbles: true }),
    );
  press({ key: "k", ctrlKey: true });
  press({ key: "Escape" });
  expect(search).toHaveBeenCalledOnce();
  expect(back).not.toHaveBeenCalled();
  dialog.remove();
});
