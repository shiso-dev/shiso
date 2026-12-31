import { dismiss, getNotifications, notify, subscribe } from "./notifications";

/** Ends the one message about a refused copy. */
let unsay = () => {};

/** Copy `value`. Where the browser will not (plain http has no clipboard, and one may refuse), the
 * `shown` value is selected for Ctrl C and one line says so, for as long as that is true: until the
 * next attempt, or the value or its selection has gone. `many` for a plural `what`. */
export async function copyText(
  value: string,
  shown: Element | null | (() => Element | null),
  what: string,
  many = false,
): Promise<boolean> {
  unsay();
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch {
    const element = typeof shown === "function" ? shown() : shown;
    const selected = select(element);
    const [is, it] = many ? ["are", "them"] : ["is", "it"];
    unsay(); // a second press while the first was still being refused
    const said = notify(
      selected
        ? `Could not copy. The ${what} ${is} selected, copy ${it} from there.`
        : `Could not copy. Select the ${what} and copy ${it}.`,
      "error",
    );
    const stop = element && whileSelected(element, () => dismiss(said));
    // however the message ends, nothing keeps the field after it
    const release = subscribe(() => {
      if (getNotifications().items.some((item) => item.id === said)) return;
      release();
      stop?.();
      unsay = () => {};
    });
    unsay = () => dismiss(said);
    return false;
  }
}

const isField = (
  element: Element | null,
): element is HTMLInputElement | HTMLTextAreaElement =>
  element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement;

/** Whether there was something to select. */
function select(shown: Element | null) {
  if (isField(shown)) {
    shown.focus();
    shown.select();
  } else if (shown) window.getSelection()?.selectAllChildren(shown);
  return Boolean(shown);
}

/** Calls `gone` when `element` is no longer on screen or selected, until the returned stop. */
function whileSelected(element: Element, gone: () => void) {
  const selected = () => {
    if (!element.isConnected || element.closest("[hidden]")) return false;
    // reading the message itself takes nothing back
    if (document.activeElement?.closest("[data-react-aria-top-layer]"))
      return true;
    if (isField(element))
      return (
        element === document.activeElement &&
        element.selectionStart !== element.selectionEnd
      );
    const selection = window.getSelection();
    return Boolean(
      selection &&
      !selection.isCollapsed &&
      element.contains(selection.anchorNode),
    );
  };
  const check = () => {
    if (!selected()) gone();
  };
  const watcher = new MutationObserver(check);
  watcher.observe(document.body, {
    subtree: true,
    childList: true,
    attributeFilter: ["hidden"],
  });
  document.addEventListener("selectionchange", check);
  document.addEventListener("focusin", check);
  const stop = () => {
    watcher.disconnect();
    document.removeEventListener("selectionchange", check);
    document.removeEventListener("focusin", check);
  };
  return stop;
}
