import { useEffect, useState } from "react";
import { ApiError } from "../../api/client";
import styles from "./Views.module.css";
import { isNetworkError } from "../../api/connection";
import { SLOW_REQUEST_MS } from "../../lib/limits";
import { Button } from "../ui/Button";
import { Skeleton, type SkeletonShape } from "./Skeleton";
import { serverErrorBody } from "../../lib/error-routing";

/** A crash shown inline (a query block) still names its error ID (decision 0132). */
export function ErrorId({ error }: { error?: Error | null }) {
  const id = serverErrorBody(error)?.error_id;
  return id ? (
    <>
      {" "}
      Error ID <code>{id}</code>
    </>
  ) : null;
}

export function errorTitle(error: Error) {
  return error instanceof ApiError && error.status === 404
    ? "Not found"
    : error instanceof ApiError && error.status === 403
      ? "Not allowed"
      : "Could not load this page";
}
export function RequestState({
  error,
  label,
  retry,
  shape = "list",
  buttons = false,
}: {
  error?: Error | null;
  label: string;
  retry: () => void;
  /** The loading skeleton: the view type that is coming (feature 1). */
  shape?: SkeletonShape;
  /** A record page: hold the frame's buttons row (Skeleton). */
  buttons?: boolean;
}) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), SLOW_REQUEST_MS);
    return () => window.clearTimeout(timer);
  }, []);
  // A lost connection is the shell banner's to report: this block just waits for it.
  const waiting = isNetworkError(error);
  // A refusal (not found, not allowed) is not cured by asking again: the way back is the breadcrumb.
  const refused =
    error instanceof ApiError && (error.status === 404 || error.status === 403);
  return (
    <div
      aria-busy={!error || waiting}
      className={error && !waiting ? styles.empty : undefined}
    >
      <p
        role={error && !waiting ? "alert" : "status"}
        className={!error && !slow ? styles.sr : undefined}
      >
        {waiting
          ? "Waiting for the connection…"
          : (error?.message ??
            (slow ? "This is taking longer than usual." : `Loading ${label}`))}
        {!waiting && <ErrorId error={error} />}
      </p>
      {(!error || waiting) && <Skeleton shape={shape} buttons={buttons} />}
      {(error || slow) && !waiting && !refused && (
        <Button icon="refresh-cw" onPress={retry}>
          Try again
        </Button>
      )}
    </div>
  );
}
