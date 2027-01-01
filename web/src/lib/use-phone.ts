import { useSyncExternalStore } from "react";

const PHONE = "(max-width: 45rem)";

const subscribe = (changed: () => void) => {
  const media = window.matchMedia?.(PHONE);
  media?.addEventListener("change", changed);
  return () => media?.removeEventListener("change", changed);
};

/** The width of a phone, where the shell and a record's header are drawn another way. */
export const usePhone = () =>
  useSyncExternalStore(
    subscribe,
    () => window.matchMedia?.(PHONE).matches ?? false,
  );
