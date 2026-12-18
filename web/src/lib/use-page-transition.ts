import type { HistoryState } from "@tanstack/history";
import type { AnyRouter } from "@tanstack/react-router";
import type { NavigationKind } from "./navigation";

interface HistoryEvent {
  location: { href: string; state: HistoryState };
  action: { type: string };
}

/** Decision 0131: only a pointer-initiated drill-in or context change fades, and never a history
 * traversal (back, forward) or reduced motion. Everything else is instant. */
export function shouldFade(
  kind: NavigationKind | undefined,
  pointer: boolean | undefined,
  action: string,
  reduced: boolean,
) {
  return (
    (kind === "drill-in" || kind === "context") &&
    pointer === true &&
    (action === "PUSH" || action === "REPLACE") &&
    !reduced
  );
}

/** Tells the router, before each navigation loads, whether the page change is run as a View
 * Transition (the 150 ms fade styled in transitions.css). A change of state alone (the breadcrumb
 * rewrite after a drill-in) is not a page change. Browsers without the API stay instant: the
 * router only calls it when it exists. */
export function installPageTransition(router: AnyRouter) {
  let href = router.history.location.href;
  router.history.subscribe(({ location, action }: HistoryEvent) => {
    const changed = location.href !== href;
    href = location.href;
    router.shouldViewTransition =
      changed &&
      shouldFade(
        location.state.navigationKind,
        location.state.pointer,
        action.type,
        window.matchMedia("(prefers-reduced-motion: reduce)").matches,
      );
  });
}
