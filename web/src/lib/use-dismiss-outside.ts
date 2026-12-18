import { useEffect, useRef, type RefObject } from "react";

/**
 * Non-modal popovers get no outside dismissal from react-aria, so a panel closes here: a
 * pointer press, or focus arriving, anywhere outside every `inside` element (its popover and
 * its trigger box) calls `dismiss`. Presses inside the trigger never reach it, so they cannot
 * close the panel and reopen it.
 */
export function useDismissOutside(
  inside: RefObject<Element | null>[],
  dismiss: () => void,
  enabled = true,
) {
  const latest = useRef({ inside, dismiss });
  latest.current = { inside, dismiss };
  useEffect(() => {
    if (!enabled) return;
    const outside = (event: Event) => {
      const target = event.target;
      if (!(target instanceof Node) || !target.isConnected) return;
      // a Select opened inside a panel draws its list in a portal outside it
      // the error dialog opens over a panel without closing it, so a draft in it survives
      if (
        target instanceof Element &&
        target.closest(".select-popover, [data-error-dialog]")
      )
        return;
      if (latest.current.inside.some((ref) => ref.current?.contains(target)))
        return;
      latest.current.dismiss();
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("focusin", outside, true);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("focusin", outside, true);
    };
  }, [enabled]);
}
