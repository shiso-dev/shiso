import { useRef, useState, type ComponentProps } from "react";
import { Button } from "../ui/Button";
import { reportError } from "../../lib/error-routing";
import type { ActionWords } from "../../lib/action-words";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";

/** The one confirmation of every destructive verb (decision 0176, Q8): the title and the record's
 * name come from `actionWords`, then the sentence the view's XML declares. `confirm` does the work;
 * the dialog closes when it ends. */
export default function ConfirmDialog({
  words,
  label,
  sentence,
  confirm,
  close,
  restoreFocus,
}: {
  words: ActionWords;
  label: string;
  sentence: string;
  confirm: () => Promise<void>;
  close: () => void;
  restoreFocus?: ComponentProps<typeof DialogShell>["restoreFocus"];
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
      restoreFocus={restoreFocus}
      close={() => {
        if (!busy.current) close();
      }}
    >
      <DialogHeader title={words.title} close={close} disabled={pending} />
      <DialogBody>
        {words.subject && <p>{words.subject}</p>}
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
