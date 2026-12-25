import { useEffect, useState } from "react";
import { useIsFetching, useQueryClient } from "@tanstack/react-query";
import { useRouter, useRouterState } from "@tanstack/react-router";
import { useHeld } from "../api/connection";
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
    // A read that has failed already is said where it failed; asking again is the button's.
    predicate: (query) =>
      query.state.data === undefined &&
      query.state.errorUpdateCount === 0 &&
      query.getObserversCount() > 0,
  });
  const busy = routing || reading > 0;
  return {
    busy,
    shown: useAfter(busy, LOADING_DELAY_MS),
    slow: useAfter(busy, SLOW_REQUEST_MS),
  };
}

/** A small "Loading…" badge in the bottom right corner, after a short delay; Try again once it is slow.
 * It also says that a press (Edit, "Search more…") was heard and waits for the connection. */
export function LoadingIndicator({
  loading,
}: {
  loading: ReturnType<typeof useLoading>;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const held = useHeld();
  if (held)
    return (
      <p role="status" className={styles.badge}>
        Waiting for the connection…
      </p>
    );
  if (!loading.shown) return null;
  /** Gives up on the reads that have no answer and asks for them again: loading the page again
   * alone would only join the request that hangs. */
  function again() {
    void client.resetQueries({
      predicate: (query) => query.state.data === undefined,
    });
    void router.invalidate();
  }
  return (
    <p role="status" className={styles.badge}>
      Loading…
      {loading.slow && (
        <Button icon="refresh-cw" onPress={again}>
          Try again
        </Button>
      )}
    </p>
  );
}
