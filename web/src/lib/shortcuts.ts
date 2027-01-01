import { useEffect, useRef, useSyncExternalStore } from "react";

/** The one shortcut registry (U5r3b, feature 4). Every keyboard shortcut is declared here and
 * handled through `useShortcut`; nothing else listens for a shortcut on `keydown`
 * (shortcuts.gate.test.ts fails if a component does). Tooltips, menu items, the command menu,
 * `aria-keyshortcuts` and the `?` sheet all read this table, so a key is written once. */
export type Scope = "global" | "record" | "list" | "dialog";

export interface ShortcutDef {
  /** "mod+k": `mod` is Ctrl, or ⌘ on macOS. The first entry is the one shown. */
  keys: string[];
  label: string;
  scope: Scope;
  /** Still fires while typing in a field (Ctrl S and Escape, as before; Ctrl K opens from a field). */
  allowInField?: boolean;
  /** Heard on the way down: react-aria's buttons stop Escape before it reaches the window. An
   * open menu or dialog holds the focus, so an Escape pressed inside one is left to it. */
  capture?: boolean;
  /** A visible button carries it: that button gets `aria-keyshortcuts` and a hint. */
  button?: boolean;
}

export const SHORTCUTS = {
  commands: {
    keys: ["mod+k", "mod+p"],
    label: "Search and commands",
    scope: "global",
    allowInField: true,
    // a menu's button keeps every key to itself, so this is heard before it
    capture: true,
  },
  sheet: { keys: ["?"], label: "Open this list", scope: "global" },
  messages: {
    keys: ["F6"],
    label: "Go to the messages and back",
    scope: "global",
    allowInField: true,
  },
  save: {
    keys: ["mod+s"],
    label: "Save",
    scope: "record",
    allowInField: true,
    button: true,
  },
  leave: {
    keys: ["Escape"],
    label: "Stop editing",
    scope: "record",
    allowInField: true,
  },
  previous: {
    keys: ["Escape"],
    label: "Previous view",
    scope: "global",
    capture: true,
  },
  send: {
    keys: ["mod+Enter"],
    label: "Send what you wrote in the history",
    scope: "record",
    allowInField: true,
    button: true,
  },
  closeSearch: {
    keys: ["Escape"],
    label: "Close the search panel",
    scope: "list",
    allowInField: true,
  },
} as const satisfies Record<string, ShortcutDef>;
export type ShortcutId = keyof typeof SHORTCUTS;

export function isMac(): boolean {
  return (
    typeof navigator !== "undefined" &&
    /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)
  );
}

function parse(spec: string) {
  const parts = spec.split("+");
  return { mod: parts.includes("mod"), key: parts[parts.length - 1] };
}

function matches(event: KeyboardEvent, spec: string): boolean {
  const { mod, key } = parse(spec);
  return (
    event.key.toLowerCase() === key.toLowerCase() &&
    (event.ctrlKey || event.metaKey) === mod &&
    !event.altKey
  );
}

const KEY_NAMES: Record<string, string> = { Escape: "Esc" };

/** The parts to draw as key caps. */
export function shortcutKeys(id: ShortcutId, mac = isMac()): string[] {
  const { mod, key } = parse(SHORTCUTS[id].keys[0]);
  const name = KEY_NAMES[key] ?? (key.length === 1 ? key.toUpperCase() : key);
  return mod ? [mac ? "⌘" : "Ctrl", name] : [name];
}

/** The `aria-keyshortcuts` value: Control on Windows and Linux, Meta on macOS. */
export function ariaKeyShortcuts(id: ShortcutId, mac = isMac()): string {
  return SHORTCUTS[id].keys
    .map((spec) => {
      const { mod, key } = parse(spec);
      const name = key.length === 1 ? key.toUpperCase() : key;
      return mod ? `${mac ? "Meta" : "Control"}+${name}` : name;
    })
    .join(" ");
}

type Handler = (event: KeyboardEvent) => void;
interface Entry {
  id: ShortcutId;
  handler: { current: Handler };
}
let entries: Entry[] = [];
let active: ShortcutId[] = [];
const listeners = new Set<() => void>();

export function inField(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return Boolean(
    element &&
    (/^(INPUT|TEXTAREA|SELECT)$/.test(element.tagName) ||
      element.isContentEditable),
  );
}

export function dispatch(event: KeyboardEvent, down = false) {
  const typing = inField(event.target);
  const target = event.target as Element | null;
  const overlay = target?.closest?.('[role="menu"], [role="dialog"]');
  if (down && event.key === "Escape" && overlay) return;
  for (const entry of entries) {
    const def: ShortcutDef = SHORTCUTS[entry.id];
    if (Boolean(def.capture) !== down) continue;
    if (typing && !def.allowInField) continue;
    if (def.keys.some((spec) => matches(event, spec)))
      entry.handler.current(event);
  }
}

const bubbled = (event: KeyboardEvent) => dispatch(event);
const captured = (event: KeyboardEvent) => dispatch(event, true);

function changed() {
  const ids = [...new Set(entries.map((entry) => entry.id))];
  if (ids.join() !== active.join()) active = ids;
  if (entries.length) {
    window.addEventListener("keydown", bubbled);
    window.addEventListener("keydown", captured, true);
  } else {
    window.removeEventListener("keydown", bubbled);
    window.removeEventListener("keydown", captured, true);
  }
  listeners.forEach((listener) => listener());
}

/** Registers a handler for a catalogued shortcut while the component is mounted. */
export function useShortcut(id: ShortcutId, handler: Handler, enabled = true) {
  const latest = useRef(handler);
  latest.current = handler;
  useEffect(() => {
    if (!enabled) return;
    const entry = { id, handler: latest };
    entries = [...entries, entry];
    changed();
    return () => {
      entries = entries.filter((item) => item !== entry);
      changed();
    };
  }, [id, enabled]);
}

/** Calls `handler` when the person just starts typing: a character outside any field, menu or
 * dialog that is no shortcut (the home menu hands it to the search box). */
export function useTyping(handler: () => void) {
  useEffect(() => {
    const typed = (event: KeyboardEvent) => {
      const target = event.target as Element | null;
      if (
        event.defaultPrevented ||
        event.key.length !== 1 ||
        event.key === " " ||
        event.ctrlKey ||
        event.metaKey ||
        event.altKey ||
        inField(target) ||
        target?.closest?.('[role="menu"], [role="dialog"]') ||
        Object.values(SHORTCUTS).some((def) =>
          def.keys.some((spec) => matches(event, spec)),
        )
      )
        return;
      handler();
    };
    window.addEventListener("keydown", typed);
    return () => window.removeEventListener("keydown", typed);
  }, [handler]);
}

/** The shortcuts that work on the current page. */
export function useActiveShortcuts(): ShortcutId[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => active,
  );
}
