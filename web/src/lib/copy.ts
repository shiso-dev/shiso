import { notify } from "./notifications";

/** Copy `value`. Where the browser will not (plain http has no clipboard, and one may refuse), the
 * `shown` value is selected for Ctrl C and one line says so; `many` for a plural `what`. */
export async function copyText(
  value: string,
  shown: Element | null | (() => Element | null),
  what: string,
  many = false,
): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {
    const selected = select(typeof shown === "function" ? shown() : shown);
    const [is, it] = many ? ["are", "them"] : ["is", "it"];
    notify(
      selected
        ? `Could not copy. The ${what} ${is} selected, copy ${it} from there.`
        : `Could not copy. Select the ${what} and copy ${it}.`,
      "error",
    );
    return false;
  }
}

/** Whether there was something to select. */
function select(shown: Element | null) {
  if (shown instanceof HTMLInputElement) {
    shown.focus();
    shown.select();
  } else if (shown) window.getSelection()?.selectAllChildren(shown);
  return Boolean(shown);
}
