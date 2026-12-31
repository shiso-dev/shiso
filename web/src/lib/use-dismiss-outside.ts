import { useEffect, useRef, type RefObject } from "react";

/** What a panel counts as its own although it is drawn outside it, in a portal: the list of a
 * Select or a record field, a window that opens over the panel, and the messages (react-aria's
 * mark for what lies over everything). */
export const OVER_PANEL =
  ".select-popover, [data-over-panel], [data-react-aria-top-layer]";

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
      // a draft in the panel survives what opens over it
      if (target instanceof Element && target.closest(OVER_PANEL)) return;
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
