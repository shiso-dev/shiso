/** Record fields that are still looking up what was typed: a save waits for them. */
export const choosing = new Set<Promise<unknown>>();

// Boxes whose words name no record (yet): nothing is saved from them.
const unchosen = new Set<HTMLInputElement>();
const listeners = new Set<() => void>();

export function holdWords(box: HTMLInputElement | null, held: boolean) {
  if (!box) return;
  if (held) unchosen.add(box);
  else unchosen.delete(box);
  listeners.forEach((listener) => listener());
}
export function watchWords(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}
const holding = (prefix: string) =>
  [...unchosen].find((box) => box.id.startsWith(prefix));
export const holdsWords = (prefix: string) => Boolean(holding(prefix));

/** Lets the record fields under `prefix` (of their ids) settle what was typed; false, with the
 * focus in the field, when one holds words that name no record. */
export async function allChosen(prefix: string) {
  // a shortcut leaves the cursor in the field: a record field settles its words when left
  const field = document.activeElement;
  if (field instanceof HTMLElement && field.getAttribute("role") === "combobox")
    field.blur();
  await Promise.all(choosing);
  const left = holding(prefix);
  left?.focus();
  return !left;
}
