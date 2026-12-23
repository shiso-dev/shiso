import { useEffect, useState } from "react";
import { useIsFetching } from "@tanstack/react-query";
import { useRouter, useRouterState } from "@tanstack/react-router";
import { LOADING_DELAY_MS, SLOW_REQUEST_MS } from "../lib/limits";
import { Button } from "./ui/Button";
import styles from "./LoadingIndicator.module.css";

/** True once `on` has held for `ms`; false at once when it ends. */
function useAfter(on: boolean, ms: number) {
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (!on) return setLate(false);
    const timer = window.setTimeout(() => setLate(true), ms);
    return () => window.clearTimeout(timer);
  }, [on, ms]);
  return late;
}

/** The one loading state of the app (decision 0175): a page is loading while the router moves to
 * it, or while a query that has no data yet is read. The screen stays as it is meanwhile. */
export function useLoading() {
  const routing = useRouterState({ select: (state) => state.isLoading });
  const reading = useIsFetching({
    // Only a read a screen waits on: a hover prefetch has no observer.
    predicate: (query) =>
      query.state.data === undefined && query.getObserversCount() > 0,
  });
  const busy = routing || reading > 0;
  return {
    busy,
    shown: useAfter(busy, LOADING_DELAY_MS),
    slow: useAfter(busy, SLOW_REQUEST_MS),
  };
}

/** A small "Loading…" badge in the bottom right corner, after a short delay; Try again once it is slow. */
export function LoadingIndicator({
  loading,
}: {
  loading: ReturnType<typeof useLoading>;
}) {
  const router = useRouter();
  if (!loading.shown) return null;
  return (
    <p role="status" className={styles.badge}>
      Loading…
      {loading.slow && (
        <Button icon="refresh-cw" onPress={() => void router.invalidate()}>
          Try again
        </Button>
      )}
    </p>
  );
}
