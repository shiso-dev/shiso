import type { ReactNode } from "react";
import { isNetworkError } from "../../api/connection";
import { Button } from "../ui/Button";
import styles from "./Views.module.css";
import { ErrorId } from "./RequestState";

/** A block's own refusal (the server answered with an error) with the shared retry button. A
 * lost connection is not the block's to report: the shell's one banner says it, and the block
 * keeps its last data, so this draws nothing for it (decision 0130). */
export function ErrorNotice({
  error,
  retry,
  children,
}: {
  error: Error;
  retry: () => void;
  children?: ReactNode;
}) {
  if (isNetworkError(error)) return null;
  return (
    <p className={styles.notice} role="alert">
      {children ?? error.message}
      <ErrorId error={error} />{" "}
      <Button icon="refresh-cw" onPress={retry}>
        Try again
      </Button>
    </p>
  );
}
