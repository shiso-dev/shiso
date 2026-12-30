import { notify } from "./notifications";

/** Copy `value`. Where the browser will not (plain http has no clipboard, and one may refuse), the
 * `shown` value is selected for Ctrl C and one line says so. */
export async function copyText(
  value: string,
  shown: Element | null | (() => Element | null),
  what: string,
): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {
    select(typeof shown === "function" ? shown() : shown);
    notify(`Could not copy. Select the ${what} and copy it.`, "error");
    return false;
  }
}

function select(shown: Element | null) {
  if (shown instanceof HTMLInputElement) {
    shown.focus();
    shown.select();
  } else if (shown) window.getSelection()?.selectAllChildren(shown);
}
