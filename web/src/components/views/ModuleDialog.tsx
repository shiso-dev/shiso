import { useRef, useState } from "react";
import { Button } from "../ui/Button";
import { writeJSON } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import type { ModelConfig, RecordData } from "../../lib/view-types";
import { FieldGroup, FieldRow } from "./FieldInput";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { text } from "./Fields";
import { PermissionChips } from "./ModuleForm";
import { notify } from "../Toasts";
import { recordPath } from "../../api/model-path";

const WORDS: Record<string, { title: string; button: string }> = {
  install: { title: "Install", button: "Install" },
  disable: { title: "Disable", button: "Disable" },
  delete_data: { title: "Delete", button: "Delete module and data" },
};
const asList = (value: unknown): string[] =>
  Array.isArray(value) ? value.map(String) : [];

/** Install, Disable and Delete of a module: shows the plan and what it asks for, then records the
 * wanted state. Install holds only for the files whose requests are shown (`files_digest`). Nothing is applied here; the change waits for the apply step. */
export default function ModuleDialog({
  verb,
  sentence,
  config,
  record,
  close,
}: {
  verb: string;
  /** The button's declared `confirm` sentence, shown for the destructive verb. */
  sentence: string;
  config: ModelConfig;
  record: RecordData;
  close: () => void;
}) {
  const { queryClient, startData } = useServices();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [typed, setTyped] = useState("");
  const name = text(record.name);
  const deleting = verb === "delete_data";
  const body =
    verb === "install"
      ? { files_digest: text(record.files_digest) }
      : deleting
        ? { name: typed }
        : undefined;
  async function confirm() {
    if (!record.actions?.[verb]?.allowed || busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const result = await writeJSON<RecordData>(
        recordPath(config.endpoint, record.id, verb),
        "POST",
        startData.csrf_token,
        body,
      );
      queryClient.setQueryData(
        ["record", config.endpoint, String(record.id)],
        result,
      );
      await queryClient.invalidateQueries({
        predicate: (query) =>
          query.queryKey[0] !== "views" && query.queryKey[0] !== "record",
      });
      if (deleting)
        notify(`${name} will be deleted when the change is applied.`);
      close();
    } catch (failure) {
      reportError(failure);
      // the files may have changed: show what they ask for now
      await queryClient.invalidateQueries({
        queryKey: ["record", config.endpoint, String(record.id)],
      });
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const { title, button } = WORDS[verb];
  const tables = Array.isArray(record.delete_plan)
    ? (record.delete_plan as { table: string; rows: number }[])
    : [];
  return (
    <DialogShell
      swipeable={false}
      dismissable={!pending}
      close={() => {
        if (!busy.current) close();
      }}
    >
      <DialogHeader
        title={`${title} ${name}?`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        {verb === "install" && (
          <>
            <p>These modules will be installed:</p>
            <ul aria-label="Modules to install">
              {asList(record.install_plan).map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
            <PermissionChips
              value={record.security_changes}
              node={{ label: "Needs your confirmation" }}
            />
            <p>
              An add-on is code that runs inside SHISO and can do more than is
              shown here. Install it only if you trust its author.
            </p>
          </>
        )}
        {verb === "disable" && (
          <p>
            {name} will be switched off. Its data is kept, and it can be
            installed again.
          </p>
        )}
        {deleting && (
          <>
            <p>{sentence} These tables would be deleted:</p>
            <ul aria-label="Tables to delete">
              {tables.map((item) => (
                <li key={item.table}>{`${item.table}: ${item.rows} rows`}</li>
              ))}
            </ul>
            <FieldGroup>
              <FieldRow label={`Type ${name} to confirm`} htmlFor="module-name">
                <input
                  id="module-name"
                  value={typed}
                  autoComplete="off"
                  onChange={(event) => setTyped(event.currentTarget.value)}
                />
              </FieldRow>
            </FieldGroup>
          </>
        )}
        <p>
          This records the change. It takes effect when the change is applied.
        </p>
      </DialogBody>
      <DialogFooter>
        <Button
          kind={deleting ? "danger" : "primary"}
          loading={pending}
          isDisabled={deleting && typed !== name}
          onPress={() => void confirm()}
        >
          {button}
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
