import { Component, useEffect, useState, type ReactNode } from "react";
import type { ErrorComponentProps } from "@tanstack/react-router";
import { NetworkError, onRecovered, probe } from "../api/connection";
import { isMissingCode, reportError } from "../lib/error-routing";
import { RequestState } from "./views/RequestState";
import { Button } from "./ui/Button";
import styles from "./ErrorDialog.module.css";

/** What the page shows when rendering it threw: never a blank page. The full error dialog (with
 * the client stack) opens over it; this is what stays behind, with a way back. */
export function CrashPanel({ retry }: { retry: () => void }) {
  return (
    <section className={styles.crash} role="alert">
      <h1>This page did not load</h1>
      <p>Drawing it failed. Try again, or go back to Attention.</p>
      <div>
        <Button kind="primary" onPress={retry}>
          Try again
        </Button>
        <a href="/attention">Open Attention</a>
      </div>
    </section>
  );
}

/** The router's `defaultErrorComponent`: a route that throws while rendering. */
export function RouteError({ error, reset }: ErrorComponentProps) {
  const missing = isMissingCode(error);
  // whether the server answers, asked only when the page's code did not arrive
  const [up, setUp] = useState<boolean>();
  useEffect(() => void reportError(error), [error]);
  useEffect(() => {
    if (!missing) return;
    void probe().then(setUp);
    // only a new load asks for the code again; the panel has replaced what stood here
    return onRecovered(() => window.location.reload());
  }, [missing]);
  if (!missing) return <CrashPanel retry={reset} />;
  if (up === undefined) return null;
  return up ? (
    <CrashPanel retry={() => window.location.reload()} />
  ) : (
    <RequestState page error={new NetworkError()} retry={reset} />
  );
}

/** Around the whole routed app, for what the router's own boundary does not hold (the shell). */
export class ErrorBoundary extends Component<
  { children: ReactNode },
  { error: unknown; failed: boolean }
> {
  state = { error: null as unknown, failed: false };
  static getDerivedStateFromError(error: unknown) {
    return { error, failed: true };
  }
  componentDidCatch(error: unknown) {
    reportError(error);
  }
  render() {
    return this.state.failed ? (
      <CrashPanel retry={() => window.location.reload()} />
    ) : (
      this.props.children
    );
  }
}
