import { useEffect, useRef } from "react";
import { useMutation } from "@tanstack/react-query";

/** What a window asks the server for by a POST, once per opening: never again on focus or when
 * other data is read again, as a query would. `mutate` asks again after a failure. */
export function useAskedOnce<T>(ask: () => Promise<T>) {
  // the window shows the refusal itself: no second window over it
  const asking = useMutation({ mutationFn: ask, meta: { saysItsOwn: true } });
  const asked = useRef(false);
  const { mutate } = asking;
  useEffect(() => {
    if (asked.current) return;
    asked.current = true;
    mutate();
  }, [mutate]);
  return asking;
}
