/** Once the message about a refused copy is gone, nothing keeps the field it was about. */
import { afterEach, expect, it, vi } from "vitest";
import { dismiss, getNotifications } from "./notifications";
import { copyText } from "./copy";

afterEach(() => {
  getNotifications().items.forEach((item) => dismiss(item.id));
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

it.each([
  ["dismissed or expired", () => dismiss(getNotifications().items[0].id)],
  [
    "taken back by the lost selection",
    () => {
      document.querySelector("input")!.setSelectionRange(0, 0);
      document.dispatchEvent(new Event("selectionchange"));
    },
  ],
])("releases the field when its message is %s", async (_, end) => {
  vi.stubGlobal("navigator", {});
  document.body.innerHTML = '<input readonly value="abc">';
  await copyText("abc", document.querySelector("input"), "link");
  const disconnect = vi.spyOn(MutationObserver.prototype, "disconnect");
  const removed = vi.spyOn(document, "removeEventListener");
  end();
  expect(getNotifications().items).toEqual([]);
  expect(disconnect).toHaveBeenCalledTimes(1);
  expect(removed.mock.calls.map(([type]) => type)).toEqual([
    "selectionchange",
    "focusin",
  ]);
  // and the next copy has nothing left to end
  await copyText("abc", null, "link");
  expect(disconnect).toHaveBeenCalledTimes(1);
});
