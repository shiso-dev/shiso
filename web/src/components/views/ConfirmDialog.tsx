import { useRef, useState, type ComponentProps, type ReactNode } from "react";
import { Button } from "../ui/Button";
import { isNetworkError } from "../../api/connection";
import { reportError } from "../../lib/error-routing";
import type { ActionWords } from "../../lib/action-words";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";

/** The one confirmation of every verb that asks first (decision 0176, Q8): the title and the record's
 * name come from `actionWords`, then the sentence the view's XML declares. `confirm` does the work;
 * the dialog closes when it ends. */
export default function ConfirmDialog({
  words,
  label,
  sentence,
  facts,
  destructive,
  confirm,
  close,
  restoreFocus,
}: {
  words: ActionWords;
  label: string;
  sentence: string;
  /** The values the person confirms, below the sentence. */
  facts?: ReactNode;
  /** Something is lost: the button is red. */
  destructive: boolean;
  confirm: () => Promise<void>;
  close: () => void;
  restoreFocus?: ComponentProps<typeof DialogShell>["restoreFocus"];
}) {
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState("");
  async function run() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setFailed("");
    try {
      await confirm();
      close();
    } catch (error) {
      reportError(error);
      setFailed(
        // no answer, or a gateway that stopped waiting: the server may have done it
        isNetworkError(error) ||
          [502, 504].includes((error as { status?: number }).status ?? 0)
          ? "No answer came, so it is not known whether this was done."
          : "This was not done.",
      );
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
        {facts}
        {failed && <p role="alert">{failed}</p>}
      </DialogBody>
      <DialogFooter>
        <Button
          kind={destructive ? "danger" : "primary"}
          loading={pending}
          onPress={() => void run()}
        >
          {label}
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
