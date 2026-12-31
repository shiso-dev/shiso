import { useEffect, useRef } from "react";
import { signIn } from "../api/client";

/** Forms with changes that are not saved yet. The sign-out warning mentions what is lost
 * (decision 0123). */
let held = 0;
export function holdUnsaved() {
  held += 1;
  return () => {
    held -= 1;
  };
}
/** What a shown link or token and a half-written message would lose, with the forms' count. */
const losses = new Set<() => boolean>();
export const hasUnsaved = () =>
  held > 0 || [...losses].some((losing) => losing());

/** The browser's own question before the page is reloaded or closed, asked while `losing()`,
 * never once the page is leaving. */
export function warnBeforeUnload(losing: () => boolean) {
  const ask = (event: BeforeUnloadEvent) => {
    if (signIn.ended || !losing()) return;
    event.preventDefault();
    event.returnValue = "";
  };
  losses.add(losing);
  window.addEventListener("beforeunload", ask);
  return () => {
    losses.delete(losing);
    window.removeEventListener("beforeunload", ask);
  };
}
export function useBeforeUnload(losing: () => boolean) {
  const latest = useRef(losing);
  latest.current = losing;
  useEffect(() => warnBeforeUnload(() => latest.current()), []);
}
