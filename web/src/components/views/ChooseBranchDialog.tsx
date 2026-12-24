import { useEffect, useId, useRef, useState } from "react";
import { writeJSON } from "../../api/client";
import { recordPath } from "../../api/model-path";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import type { RecordData } from "../../lib/view-types";
import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { FieldHelp } from "../ui/FieldHelp";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FieldGroup, FieldRow } from "./FieldInput";
import ReferencePicker from "./ReferencePicker";

const CHOICES = "/api/v1/models/source.environmentbranch/";
const BRANCHES = "/api/v1/models/source.branch/";

/** Which branch of its project's main repository an environment follows. Text
 * that is not picked from the list is no choice: "Remove branch" beside the field is what removes. */
export default function ChooseBranchDialog({
  environment,
  chosen,
  close,
}: {
  environment: RecordData;
  chosen: {
    id: number | null;
    branch: number | null;
    name: string;
    repository: string;
  };
  close: () => void;
}) {
  const { queryClient, startData } = useServices();
  const id = useId();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [branch, setBranch] = useState<string | number | null>(chosen.branch);
  const [typed, setTyped] = useState(false);
  useEffect(() => document.getElementById(id)?.focus(), [id]);
  const unchanged =
    branch == null || String(branch ?? "") === String(chosen.branch ?? "");
  const unpicked = typed && branch == null;
  async function save() {
    if (busy.current || unchanged) return;
    busy.current = true;
    setPending(true);
    try {
      const url = chosen.id ? recordPath(CHOICES, chosen.id) : CHOICES;
      await writeJSON(
        url,
        chosen.id ? "PATCH" : "POST",
        startData.csrf_token,
        chosen.id
          ? { branch: Number(branch) }
          : { environment: environment.id, branch: Number(branch) },
      );
      await queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "views",
      });
      notify("Branch chosen.");
      close();
    } catch (failure) {
      reportError(failure);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <DialogShell dismissable={!pending} close={close}>
      <DialogHeader title="Choose branch" close={close} disabled={pending} />
      <DialogBody>
        <FieldGroup>
          <FieldRow label="Branch" htmlFor={id}>
            <ReferencePicker
              id={id}
              label="Branch"
              endpoint={BRANCHES}
              only={{ repository: chosen.repository, filter: "present" }}
              value={branch}
              initialLabel={chosen.name}
              disabled={pending}
              describedBy={unpicked ? `${id}-issue` : undefined}
              onChange={(value) => {
                setTyped(true);
                setBranch(value);
              }}
            />
            {unpicked && (
              <FieldHelp tone="issue" id={`${id}-issue`}>
                Choose one from the list.
              </FieldHelp>
            )}
          </FieldRow>
        </FieldGroup>
      </DialogBody>
      <DialogFooter>
        <Button
          kind="primary"
          loading={pending}
          isDisabled={unchanged}
          onPress={() => void save()}
        >
          Choose
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
