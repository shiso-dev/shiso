import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, it } from "vitest";
import { SHORTCUTS } from "./shortcuts";

/** The gate (U5r3b): a shortcut is registered in lib/shortcuts.ts and handled through
 * `useShortcut`. A component that listens for keydown itself, or reads Ctrl/Command, is
 * a second registry, so this fails. Each exception below says why it is not a shortcut. */
const ALLOWED: Record<string, string> = {
  "lib/shortcuts.ts": "the registry: its one window listener",
  "components/SessionTimeout.tsx":
    "any key counts as the person being active; acts on no key",
  "components/ui/Tooltip.tsx":
    "Escape closes and the arrows scroll an open help, also inside a dialog, which the registry leaves alone; they work on the window, not on SHISO",
  "components/views/CardView.tsx":
    "ctrl/meta on a click opens a new tab; not a key",
  "components/views/ListView.tsx":
    "ctrl/meta on a click opens a new tab; not a key",
  "components/views/WorkspacePane.tsx":
    "ctrl/meta on a click opens a new tab; not a key",
};
// vitest runs from web/ (npm test), as every other path in this project assumes
const root = join(process.cwd(), "src");
function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)
      ? [path]
      : [];
  });
}
const files = sources(root).map((path) => ({
  name: relative(root, path).replaceAll("\\", "/"),
  text: readFileSync(path, "utf8"),
}));

it("has no shortcut keydown listener or modifier-key check outside the registry", () => {
  const offenders = files
    .filter(({ name }) => !(name in ALLOWED))
    .filter(({ text }) => /["']keydown["']|\.(ctrlKey|metaKey)\b/.test(text))
    .map(({ name }) => name);
  expect(offenders).toEqual([]);
});

it("keeps every allowlisted file in use (no stale reasons)", () => {
  for (const name of Object.keys(ALLOWED))
    expect(files.some((file) => file.name === name)).toBe(true);
});

it("gives every registered shortcut that has a button an aria-keyshortcuts button", () => {
  for (const [id, def] of Object.entries(SHORTCUTS)) {
    if (!("button" in def) || !def.button) continue;
    const users = files.filter(({ text }) => text.includes(`shortcut="${id}"`));
    expect(
      users.map(({ name }) => name),
      id,
    ).not.toEqual([]);
  }
});

it("handles every registered shortcut through useShortcut somewhere", () => {
  for (const id of Object.keys(SHORTCUTS))
    expect(
      files.some(({ text }) =>
        new RegExp(`useShortcut[(][^"]*"${id}"`).test(text),
      ),
      id,
    ).toBe(true);
});
