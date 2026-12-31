import { createContext, useContext, useRef, type ReactNode } from "react";
import {
  useLocation,
  useRouterState,
  type ParsedLocation,
} from "@tanstack/react-router";

export const PageLocation = createContext<ParsedLocation | null>(null);
// Its own context: a page may be given another location than the address's (a landing).
const Leaving = createContext(false);

/** Decision 0175: while the router loads the next page, the current screen stays on view, but
 * `useLocation` already names the next one. This keeps the location of the screen that is
 * showing, and moves on once the router has put the next screen in. */
export function PageLocationProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const loading = useRouterState({ select: (state) => state.isLoading });
  const leaf = useRouterState({ select: (state) => state.matches.at(-1) });
  const shown = useRef(location);
  const committed =
    leaf?.pathname === location.pathname &&
    JSON.stringify(leaf.search) === JSON.stringify(location.search);
  if (committed || !loading) shown.current = location;
  const leaving =
    shown.current.pathname !== location.pathname ||
    shown.current.searchStr !== location.searchStr;
  return (
    <Leaving value={leaving}>
      <PageLocation value={shown.current}>{children}</PageLocation>
    </Leaving>
  );
}

/** The location a screen belongs to: use this, not `useLocation`, inside a page. */
export function usePageLocation() {
  const latest = useLocation();
  return useContext(PageLocation) ?? latest;
}

/** A clicked page is on its way: the screen still shows the one being left. */
export function useLeaving() {
  return useContext(Leaving);
}
