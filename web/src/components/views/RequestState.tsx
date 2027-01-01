import { useRef, useState } from "react";
import { ApiError, WriteError } from "../../api/client";
import styles from "./Views.module.css";
import sheet from "../Content.module.css";
import { isNetworkError } from "../../api/connection";
import { Button } from "../ui/Button";
import { Icon } from "./Icon";
import { dialogInfo, serverErrorBody } from "../../lib/error-routing";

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
/** A read with nothing to show that has failed before: asked again, it has already forgotten
 * its error, but its message stays. */
export const failedBefore = (read?: {
  data?: unknown;
  errorUpdateCount: number;
}) => read?.data === undefined && (read?.errorUpdateCount ?? 0) > 0;

/** The read, when its failure is to be said. A refresh nobody asked for may fail once without a
 * word: what is on show stays, and the next one may well succeed. */
export function useToldFailure<
  T extends { data?: unknown; error: unknown; errorUpdateCount: number },
>(read?: T): T | undefined {
  // how many failures there had been when it last succeeded; a success does not reset the count
  const good = useRef(read ? read.errorUpdateCount - (read.error ? 1 : 0) : 0);
  if (read && !read.error) good.current = read.errorUpdateCount;
  if (!read) return undefined;
  if (read.data === undefined)
    return read.error || failedBefore(read) ? read : undefined;
  return read.error && read.errorUpdateCount - good.current >= 2
    ? read
    : undefined;
}

/** The one rule of both error messages (0175): the message stays until the answer is in, and its
 * button shows that it asks. `asking` says so for a screen drawn anew, which saw no error. */
export function useFailure(
  error: Error | null | undefined,
  retry: () => unknown,
  asking = false,
) {
  const last = useRef(error);
  if (error) last.current = error;
  const [pressed, setPressed] = useState(false);
  const again = !error && (asking || Boolean(last.current));
  return {
    shown: last.current,
    visible: Boolean(error) || again,
    busy: pressed || again,
    press() {
      setPressed(true);
      void Promise.resolve(retry()).finally(() => setPressed(false));
    },
  };
}

/** The one look for "nothing loaded" (decision 0175): what happened, what to do, and Try again
 * only where it can help. While it is still loading for the first time it shows nothing: the
 * shell's loading indicator speaks for every load. */
export function RequestState({
  error,
  retry,
  asking,
  page,
}: {
  error?: Error | null;
  retry: () => unknown;
  asking?: boolean;
  /** The whole page did not load: it stands in the card of a page that is not there. */
  page?: boolean;
}) {
  const { shown, visible, busy, press } = useFailure(error, retry, asking);
  if (!visible) return null;
  // A lost connection is the shell banner's to report: this block just waits for it.
  const offline = isNetworkError(shown);
  // A refusal (not found, not allowed) is not cured by asking again: the way back is the breadcrumb.
  const denied = refused(shown);
  const id = serverErrorBody(shown)?.error_id;
  // a refused write: its own words, not "review the messages below"
  const said =
    shown instanceof WriteError && shown.status < 500
      ? dialogInfo(shown, "message")
      : null;
  const failure = (
    <div
      className={page ? `${styles.failed} ${styles.inCard}` : styles.failed}
      role={offline ? "status" : "alert"}
    >
      <Icon name="triangle-alert" />
      <div>
        <strong>
          {offline
            ? "Nothing to show yet"
            : denied
              ? errorTitle(shown!)
              : (said?.title ?? "This did not load")}
        </strong>
        <p>
          {offline
            ? "It opens by itself when the connection is back."
            : ((shown as ApiError | undefined)?.status ?? 0) >= 500
              ? "The server had a problem. If it happens again, tell your administrator."
              : (said?.message ?? shown?.message)}
          {id && (
            <>
              {" "}
              The error ID is <code>{id}</code>.
            </>
          )}
        </p>
        {!offline && !denied && (
          <Button icon="refresh-cw" loading={busy} onPress={press}>
            Try again
          </Button>
        )}
      </div>
    </div>
  );
  return page ? <section className={sheet.sheet}>{failure}</section> : failure;
}
