import { useEffect, useRef } from "react";

/** Forms with changes that are not saved yet. The sign-out warning mentions them (decision 0123). */
let held = 0;
export function holdUnsaved() {
  held += 1;
  return () => {
    held -= 1;
  };
}
export const hasUnsaved = () => held > 0;

/** The browser's own question before the page is reloaded or closed, asked while `losing()`. */
export function warnBeforeUnload(losing: () => boolean) {
  const ask = (event: BeforeUnloadEvent) => {
    if (!losing()) return;
    event.preventDefault();
    event.returnValue = "";
  };
  window.addEventListener("beforeunload", ask);
  return () => window.removeEventListener("beforeunload", ask);
}
export function useBeforeUnload(losing: () => boolean) {
  const latest = useRef(losing);
  latest.current = losing;
  useEffect(() => warnBeforeUnload(() => latest.current()), []);
}
