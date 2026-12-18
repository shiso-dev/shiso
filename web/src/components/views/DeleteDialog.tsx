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

export default function DeleteDialog({
  config,
  record,
  metadata,
  close,
  deleted,
}: {
  config: ModelConfig;
  record: RecordData;
  metadata: ViewMetadata;
  close: () => void;
  deleted: () => void;
}) {
  const { queryClient, startData } = useServices();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  async function remove() {
    if (!record.actions?.delete?.allowed || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      await writeJSON(
        recordPath(config.endpoint, record.id),
        "DELETE",
        startData.csrf_token,
      );
      await queryClient.invalidateQueries({
        predicate: (query) =>
          query.queryKey[0] !== "views" &&
          !(
            query.queryKey[0] === "record" &&
            query.queryKey[1] === config.endpoint &&
            query.queryKey[2] === String(record.id)
          ),
      });
      queryClient.removeQueries({
        queryKey: ["record", config.endpoint, String(record.id)],
      });
      deleted();
    } catch (error) {
      reportError(error);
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
        title={`Delete ${text(record[metadata.form.title ?? "name"])}?`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        <p>
          This permanently deletes this {metadata.form.label.toLowerCase()}.
        </p>
      </DialogBody>
      <DialogFooter>
        <Button kind="danger" loading={pending} onPress={() => void remove()}>
          {`Delete ${metadata.form.label.toLowerCase()}`}
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
