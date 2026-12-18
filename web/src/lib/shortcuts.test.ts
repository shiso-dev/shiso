import { afterEach, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import {
  ariaKeyShortcuts,
  SHORTCUTS,
  shortcutKeys,
  useActiveShortcuts,
  useShortcut,
} from "./shortcuts";

afterEach(() => document.body.replaceChildren());
const press = (init: KeyboardEventInit, target: EventTarget = document.body) =>
  target.dispatchEvent(
    new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init }),
  );

it("fires a handler for its keys, with Ctrl or Command, and only while mounted", () => {
  const handler = vi.fn();
  const { unmount } = renderHook(() => useShortcut("save", handler));
  press({ key: "s", ctrlKey: true });
  press({ key: "S", metaKey: true });
  press({ key: "s" });
  press({ key: "x", ctrlKey: true });
  expect(handler).toHaveBeenCalledTimes(2);
  unmount();
  press({ key: "s", ctrlKey: true });
  expect(handler).toHaveBeenCalledTimes(2);
});

it("does not fire while typing in a field, except for shortcuts that allow it", () => {
  const help = vi.fn();
  const save = vi.fn();
  renderHook(() => {
    useShortcut("sheet", help);
    useShortcut("save", save);
  });
  const input = document.body.appendChild(document.createElement("input"));
  press({ key: "?" }, input);
  press({ key: "s", ctrlKey: true }, input);
  expect(help).not.toHaveBeenCalled();
  expect(save).toHaveBeenCalledTimes(1);
  press({ key: "?" });
  expect(help).toHaveBeenCalledTimes(1);
});

it("lists only the shortcuts that work now, and a disabled one is not listed", () => {
  const { result, rerender } = renderHook(
    ({ on }) => {
      useShortcut("save", () => {}, on);
      return useActiveShortcuts();
    },
    { initialProps: { on: true } },
  );
  expect(result.current).toEqual(["save"]);
  rerender({ on: false });
  expect(result.current).toEqual([]);
});

it("shows Ctrl on Windows and Linux and the command key on macOS", () => {
  expect(shortcutKeys("commands", false)).toEqual(["Ctrl", "K"]);
  expect(shortcutKeys("commands", true)).toEqual(["⌘", "K"]);
  expect(shortcutKeys("save", false)).toEqual(["Ctrl", "S"]);
  expect(shortcutKeys("leave", true)).toEqual(["Esc"]);
  expect(ariaKeyShortcuts("commands", false)).toBe("Control+K Control+P");
  expect(ariaKeyShortcuts("commands", true)).toBe("Meta+K Meta+P");
  expect(ariaKeyShortcuts("sheet", false)).toBe("?");
});

it("keeps every registered shortcut in a known scope with a label", () => {
  for (const def of Object.values(SHORTCUTS)) {
    expect(def.label).toBeTruthy();
    expect(["global", "record", "list", "dialog"]).toContain(def.scope);
  }
});
