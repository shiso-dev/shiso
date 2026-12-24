import { ApiError } from "../../api/client";
import styles from "./Views.module.css";
import { isNetworkError } from "../../api/connection";
import { Button } from "../ui/Button";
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

/** Not found or not allowed: the two are one page, so neither says whether a record exists. */
export const refused = (error: unknown) =>
  error instanceof ApiError && (error.status === 404 || error.status === 403);
export function errorTitle(error: Error) {
  return error instanceof ApiError && error.status === 404
    ? "Not found"
    : error instanceof ApiError && error.status === 403
      ? "Not allowed"
      : "Could not load this page";
}
/** A block that could not load. While it is still loading it shows nothing: the shell's
 * loading indicator speaks for every load (decision 0175). */
export function RequestState({
  error,
  retry,
}: {
  error?: Error | null;
  retry: () => void;
}) {
  if (!error) return null;
  // A lost connection is the shell banner's to report: this block just waits for it.
  if (isNetworkError(error))
    return <p role="status">Waiting for the connection…</p>;
  // A refusal (not found, not allowed) is not cured by asking again: the way back is the breadcrumb.
  return (
    <div className={styles.empty}>
      <p role="alert">
        {error.message}
        <ErrorId error={error} />
      </p>
      {!refused(error) && (
        <Button icon="refresh-cw" onPress={retry}>
          Try again
        </Button>
      )}
    </div>
  );
}
