import { useQuery } from "@tanstack/react-query";
import { writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";
import { useServices } from "../../lib/services";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { Button } from "../ui/Button";
import { CopyValue } from "./CopyValue";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FieldGroup, FieldRow } from "./FieldInput";
import { RequestState } from "./RequestState";

interface Line {
  command: string;
  key: string;
}

/** The yes for a server is typed on the server: this shows the line and SHISO's key. */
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
  const line = useQuery({
    queryKey: ["allow-operations", endpoint, record.id],
    queryFn: () =>
      writeJSON<Line>(
        recordPath(endpoint, record.id, "allow_operations"),
        "POST",
        startData.csrf_token,
      ),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  });
  return (
    <DialogShell close={close}>
      <DialogHeader title="Allow operations" close={close} />
      <DialogBody>
        {line.data ? (
          <>
            <p>
              Run this on the server. It first says what SHISO may then do
              there, and asks for your yes.
            </p>
            <FieldGroup>
              <FieldRow label="Command" field={false}>
                <CopyValue
                  record={record}
                  value={line.data.command}
                  node={{ label: "Command" } as ViewNode}
                />
              </FieldRow>
              <FieldRow label="Key" field={false}>
                <code>{line.data.key}</code>
              </FieldRow>
            </FieldGroup>
            <p>
              The server shows the key with its question: check that both are
              the same. To take the yes back, run{" "}
              <code>sudo shiso-agent job remove server</code> there.
            </p>
          </>
        ) : (
          <RequestState error={line.error} retry={() => void line.refetch()} />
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
