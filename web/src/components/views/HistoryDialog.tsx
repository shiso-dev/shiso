import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ApiError, readJSON, writeJSON } from "../../api/client";
import { recordPath, threadPath } from "../../api/model-path";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import type { ModelConfig, RecordData } from "../../lib/view-types";
import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { ErrorNotice } from "./ErrorNotice";
import { failedBefore } from "./RequestState";
import styles from "./Views.module.css";

interface Changed {
  detail: string;
  count: number;
}

const countLine = (count: number) =>
  count === 0
    ? "There is nothing to clear."
    : count === 1
      ? "1 entry and its files are deleted for good."
      : `${count} entries and their files are deleted for good.`;

/** Clear history: the number of entries shown is the number sent. When it changed meanwhile the
 * server refuses, the new number is shown, and the person is asked again. */
export default function HistoryDialog({
  sentence,
  config,
  record,
  name,
  close,
}: {
  /** The button's declared `confirm` sentence. */
  sentence: string;
  config: ModelConfig;
  record: RecordData;
  name: string;
  close: () => void;
}) {
  const { queryClient, startData } = useServices();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [changed, setChanged] = useState<Changed | null>(null);
  const counted = useQuery({
    queryKey: ["history-count", config.model, String(record.id)],
    queryFn: () =>
      readJSON<{ count: number }>(
        `${threadPath(config.model, record.id)}messages/?page_size=1`,
      ),
    gcTime: 0, // never a number from an earlier time
    retry: false,
  });
  // Coming back to the window counts again: the number on show stays the one first shown.
  const first = useRef<number>(undefined);
  first.current ??= counted.data?.count;
  const count = changed?.count ?? first.current;
  async function clear() {
    if (busy.current || !count) return;
    busy.current = true;
    setPending(true);
    try {
      await writeJSON(
        recordPath(config.endpoint, record.id, "clear_history"),
        "POST",
        startData.csrf_token,
        { count },
      );
      notify(`The history of ${name} was cleared.`);
      close();
      await queryClient.invalidateQueries({
        predicate: (query) =>
          !["views", "history-count"].includes(String(query.queryKey[0])),
      });
    } catch (error) {
      if (error instanceof ApiError && error.status === 409)
        setChanged(error.detail as Changed);
      else reportError(error);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <DialogShell
      swipeable={false}
      dismissable={!pending}
      close={() => {
        if (!busy.current) close();
      }}
    >
      <DialogHeader
        title={`Clear the history of ${name}?`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        {changed && (
          <p className={styles.notice} role="alert">
            {changed.detail}
          </p>
        )}
        {count === undefined && (counted.error || failedBefore(counted)) ? (
          <ErrorNotice
            error={counted.error}
            asking={failedBefore(counted)}
            retry={() => counted.refetch()}
          >
            Could not count the entries.
          </ErrorNotice>
        ) : (
          <>
            {count === undefined ? (
              <p role="status">Counting the entries…</p>
            ) : (
              <p>{countLine(count)}</p>
            )}
            {/* Its line has its place from the start: the buttons never move under the pointer. */}
            <p>{count === 0 ? "\u00a0" : sentence}</p>
          </>
        )}
      </DialogBody>
      <DialogFooter>
        <Button
          kind="danger"
          loading={pending}
          isDisabled={!count}
          onPress={() => void clear()}
        >
          Clear history
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
