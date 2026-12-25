import type { ReactNode } from "react";
import { isNetworkError } from "../../api/connection";
import { Button } from "../ui/Button";
import styles from "./Views.module.css";
import { ErrorId, refused, useFailure } from "./RequestState";

/** A block's own refusal (the server answered with an error) with the shared retry button. A
 * lost connection is not the block's to report: the shell's one banner says it, and the block
 * keeps its last data, so this draws nothing for it (decision 0130). */
export function ErrorNotice({
  error,
  retry,
  asking,
  children,
}: {
  error: Error | null;
  retry: () => unknown;
  asking?: boolean;
  children?: ReactNode;
}) {
  const { shown, visible, busy, press } = useFailure(error, retry, asking);
  if (!visible || isNetworkError(shown)) return null;
  return (
    <p className={`${styles.notice} ${styles.retryNotice}`} role="alert">
      <span>
        {children ?? shown?.message}
        <ErrorId error={shown} />
      </span>
      {!refused(shown) && (
        <Button icon="refresh-cw" loading={busy} onPress={press}>
          Try again
        </Button>
      )}
    </p>
  );
}
