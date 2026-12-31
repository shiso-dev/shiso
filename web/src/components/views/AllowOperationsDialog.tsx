import { useEffect } from "react";
import { writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";
import { useServices } from "../../lib/services";
import { useAskedOnce } from "../../lib/use-asked-once";
import { waitPoll } from "../../lib/limits";
import type { RecordData } from "../../lib/view-types";
import { Button } from "../ui/Button";
import { CommandBox } from "./CopyValue";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { text } from "./Fields";
import { RequestState } from "./RequestState";

interface Line {
  command: string;
}

/** The yes is typed on the server, so the page behind is read again while the window is open. */
function useReadAgain(endpoint: string, id: string) {
  const { queryClient } = useServices();
  useEffect(() => {
    const since = Date.now();
    let timer: ReturnType<typeof setTimeout>;
    const wait = () => {
      timer = setTimeout(() => {
        void queryClient.invalidateQueries({
          queryKey: ["record", endpoint, id],
        });
        wait();
      }, waitPoll(since));
    };
    wait();
    return () => clearTimeout(timer);
  }, [queryClient, endpoint, id]);
}

/** The yes for a server is typed on the server: this shows the line with SHISO's key. */
export default function AllowOperationsDialog({
  endpoint,
  record,
  close,
}: {
  endpoint: string;
  record: RecordData;
  close: () => void;
}) {
  const { startData } = useServices();
  const line = useAskedOnce(() =>
    writeJSON<Line>(
      recordPath(endpoint, record.id, "allow_operations"),
      "POST",
      startData.csrf_token,
    ),
  );
  useReadAgain(endpoint, String(record.id));
  return (
    <DialogShell close={close}>
      <DialogHeader
        title={`Allow operations on ${text(record.name)}`}
        close={close}
      />
      <DialogBody>
        {line.data ? (
          <>
            <p>
              Run this on the server. It first says what SHISO may then do
              there, and asks for your yes.
            </p>
            <CommandBox value={line.data.command} what="Command" />
            <p>
              The server shows this key with its question: check that it is the
              same.
            </p>
            <p>
              To take the yes back, run{" "}
              <code>sudo shiso-agent job remove server</code> there. This also
              removes every setup on this server.
            </p>
          </>
        ) : (
          <RequestState error={line.error} retry={() => line.mutate()} />
        )}
      </DialogBody>
      <DialogFooter>
        <Button kind="primary" onPress={close}>
          Done
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
