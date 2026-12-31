import { useId, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { copyText } from "../lib/copy";
import {
  closeErrorDialog,
  detailsText,
  useErrorDialog,
  type ErrorDialogInfo,
} from "../lib/error-dialog";
import { notify } from "../lib/notifications";
import { Button } from "./ui/Button";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./views/DialogFrame";
import styles from "./ErrorDialog.module.css";

/** The one error dialog, mounted once in the app (decision 0132 and U5r2b2b). A crash gets the
 * full version (error ID, technical details, copy); a plain refusal gets the title, the server's
 * message and a close button. A crash is never swiped away by accident: it has details a person
 * may still be reading or copying (the buttons, Escape and the scrim still close it). */
export function ErrorDialogHost() {
  const info = useErrorDialog();
  return info ? (
    <ErrorDialog
      key={`${info.title}|${info.errorId}|${info.message}`}
      info={info}
    />
  ) : null;
}

function ErrorDialog({ info }: { info: ErrorDialogInfo }) {
  const [open, setOpen] = useState(false);
  const [asText, setAsText] = useState(false);
  const panel = useId();
  const hasDetails = info.facts.length > 0 || !!info.trace;
  const shown = useRef<HTMLDivElement>(null);
  function reveal() {
    flushSync(() => {
      setOpen(true);
      setAsText(true);
    });
    return shown.current;
  }
  async function copy() {
    // the details are opened first: what is hidden cannot be selected
    const all = detailsText(info);
    if (await copyText(all, reveal, "details", true)) notify("Details copied.");
  }
  return (
    <DialogShell
      overPanel
      close={closeErrorDialog}
      swipeable={info.kind === "message"}
    >
      <DialogHeader title={info.title} close={closeErrorDialog} />
      <DialogBody>
        <p className={styles.message}>{info.message}</p>
        {info.errorId && (
          <p className={styles.id}>
            Error ID <code>{info.errorId}</code>
          </p>
        )}
        {hasDetails && (
          <>
            <Button
              kind="link"
              aria-expanded={open}
              aria-controls={panel}
              onPress={() => setOpen(!open)}
            >
              See technical details
            </Button>
            <div
              ref={shown}
              id={panel}
              role="group"
              aria-label="Technical details"
              hidden={!open}
              className={styles.details}
            >
              {asText ? (
                <pre className={styles.trace} tabIndex={0}>
                  {detailsText(info)}
                </pre>
              ) : (
                <>
                  <dl className={styles.facts}>
                    {info.facts.map((fact) => (
                      <div key={fact.label}>
                        <dt>{fact.label}</dt>
                        <dd>{fact.value}</dd>
                      </div>
                    ))}
                  </dl>
                  {info.trace && (
                    <pre className={styles.trace} tabIndex={0}>
                      {info.trace}
                    </pre>
                  )}
                </>
              )}
            </div>
          </>
        )}
      </DialogBody>
      <DialogFooter>
        {info.kind === "full" ? (
          <>
            <Button kind="primary" onPress={copy}>
              Copy details
            </Button>
            <Button onPress={closeErrorDialog}>Close</Button>
          </>
        ) : (
          <Button kind="primary" onPress={closeErrorDialog}>
            Close
          </Button>
        )}
      </DialogFooter>
    </DialogShell>
  );
}
