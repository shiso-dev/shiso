import { reportError } from "../../lib/error-routing";
import { useRef, useState } from "react";
import { Button } from "../ui/Button";
import { writeJSON } from "../../api/client";
import { useServices } from "../../lib/services";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
} from "../../lib/view-types";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { text } from "./Fields";
import { recordPath } from "../../api/model-path";

/** Confirms revoking a server: its agent stops being trusted, and this cannot be undone. */
export default function RevokeDialog({
  config,
  record,
  metadata,
  close,
  revoked,
}: {
  config: ModelConfig;
  record: RecordData;
  metadata: ViewMetadata;
  close: () => void;
  revoked: () => void;
}) {
  const { queryClient, startData } = useServices();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  async function revoke() {
    if (!record.actions?.revoke?.allowed || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const result = await writeJSON<RecordData>(
        recordPath(config.endpoint, record.id, "revoke"),
        "POST",
        startData.csrf_token,
      );
      queryClient.setQueryData(
        ["record", config.endpoint, String(record.id)],
        result,
      );
      await queryClient.invalidateQueries({
        predicate: (query) =>
          query.queryKey[0] !== "views" && query.queryKey[0] !== "record",
      });
      revoked();
    } catch (failure) {
      reportError(failure);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const name = text(record[metadata.form.title ?? "name"]);
  return (
    <DialogShell
      swipeable={false}
      dismissable={!pending}
      close={() => {
        if (!busy.current) close();
      }}
    >
      <DialogHeader
        title={`Revoke ${name}?`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        <p>
          Its agent stops being trusted and no new work can run on this server.
          This cannot be undone; adding the server again starts from a new
          install.
        </p>
      </DialogBody>
      <DialogFooter>
        <Button kind="danger" loading={pending} onPress={() => void revoke()}>
          Revoke server
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
