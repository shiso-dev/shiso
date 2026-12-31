import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";
import { useServices } from "../../lib/services";
import { useAskedOnce } from "../../lib/use-asked-once";
import { waitPoll } from "../../lib/limits";
import { recordQuery } from "../../lib/view-data";
import type { RecordData } from "../../lib/view-types";
import { Button } from "../ui/Button";
import { CommandBox } from "./CopyValue";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FieldGroup, FieldRow } from "./FieldInput";
import { text } from "./Fields";
import { RequestState } from "./RequestState";

interface Line {
  command: string;
}

/** The yes is typed on the server, so the page behind is read again while the window is open.
 * Gives the server's "Agent permissions" as it is now, and has its messages read when it changes. */
function usePermissions(endpoint: string, record: RecordData) {
  const { queryClient } = useServices();
  const [since] = useState(() => Date.now());
  const { data } = useQuery({
    ...recordQuery(endpoint, record.id),
    refetchInterval: () => waitPoll(since),
  });
  const said = text(data?.agent_permissions ?? record.agent_permissions);
  const before = useRef(said);
  useEffect(() => {
    if (said === before.current) return;
    before.current = said;
    void queryClient.invalidateQueries({ queryKey: ["chatter"] });
  }, [said, queryClient]);
  return said;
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
  const permissions = usePermissions(endpoint, record);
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
            {permissions && (
              <FieldGroup>
                <FieldRow label="Agent permissions" field={false}>
                  <span role="status">{permissions}</span>
                </FieldRow>
              </FieldGroup>
            )}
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
