import { useRef, useState } from "react";
import { Button } from "../ui/Button";
import { reportError } from "../../lib/error-routing";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";

/** The one confirmation of every destructive verb (decision 0176, Q8): "<Verb> <name>?" and
 * the sentence the view's XML declares. `confirm` does the work; the dialog closes when it ends. */
export default function ConfirmDialog({
  label,
  name,
  sentence,
  confirm,
  close,
}: {
  label: string;
  name: string;
  sentence: string;
  confirm: () => Promise<void>;
  close: () => void;
}) {
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  async function run() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      await confirm();
      close();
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
        title={`${label} ${name}?`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        <p>{sentence}</p>
      </DialogBody>
      <DialogFooter>
        <Button kind="danger" loading={pending} onPress={() => void run()}>
          {label}
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
