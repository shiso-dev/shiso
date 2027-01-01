import { useRef, useState } from "react";
import { Button } from "../ui/Button";
import { writeJSON } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { copyText } from "../../lib/copy";
import { useServices } from "../../lib/services";
import { useBeforeUnload } from "../../lib/unsaved";
import type { ModelConfig, RecordData } from "../../lib/view-types";
import { FieldGroup, FieldRow } from "./FieldInput";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { text } from "./Fields";
import styles from "./Views.module.css";
import { recordPath } from "../../api/model-path";

/** A link the server answered an action with: a person's sign-in link, which expires, or the
 * trigger link of a repository. */
export interface Link {
  activation_url?: string;
  trigger_url?: string;
  expires_at?: string;
}

/** Create invitation link: issues the person's sign-up link. Also shows the `newSignIn` link a
 * confirmed Reset sign-in answered with, and a new trigger link. A link exists only in React state: it is shown once, never
 * put in the query cache, and gone when the dialog closes. */
export default function InviteDialog({
  config,
  record,
  again,
  newSignIn = null,
  close,
}: {
  config: ModelConfig;
  record: RecordData;
  again: boolean;
  newSignIn?: Link | null;
  close: () => void;
}) {
  const { queryClient, startData } = useServices();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [made, setMade] = useState(newSignIn);
  // the window keeps the heading it opened with: making the link turns the person into one invited
  const [anew] = useState(again);
  const [copied, setCopied] = useState(false);
  const shown = useRef<HTMLTextAreaElement>(null);
  useBeforeUnload(() => Boolean(link));
  async function issue() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const result = await writeJSON<Link>(
        recordPath(config.endpoint, record.id, "send_invitation"),
        "POST",
        startData.csrf_token,
      );
      setMade(result);
      await queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "views",
      });
    } catch (failure) {
      reportError(failure);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const name = text(record.display_name);
  const trigger = Boolean(made?.trigger_url);
  const link = made?.trigger_url ?? made?.activation_url ?? "";
  return (
    // the link is shown once: nothing but Done and the cross closes it
    <DialogShell
      dismissable={!pending && !link}
      close={close}
      // Back to what opened it, said by name: the first invitation puts another button there, and
      // the menu behind a new sign-in link may not have the focus again when this window is drawn.
      restoreFocus={({ defaultTarget }) =>
        document.querySelector<HTMLElement>(
          newSignIn
            ? '[aria-label="Record actions"]'
            : '[data-action="send_invitation_again"]',
        ) ?? defaultTarget
      }
    >
      <DialogHeader
        title={
          trigger
            ? "New trigger link"
            : newSignIn
              ? "New sign-in link"
              : anew
                ? "New invitation link"
                : "Invitation link"
        }
        close={close}
        disabled={pending}
      />
      <DialogBody>
        {link ? (
          <>
            <p>
              {trigger
                ? "Enter this link at your Git host or in your script."
                : `Send this link to ${name}.`}{" "}
              It is shown only now; after you close this window it cannot be
              shown again.
            </p>
            <FieldGroup>
              <FieldRow label="Link" htmlFor="invite-link">
                <textarea
                  ref={shown}
                  id="invite-link"
                  className={`${styles.secret} ${styles.whole}`}
                  rows={2}
                  readOnly
                  value={link}
                  onFocus={(event) => event.currentTarget.select()}
                />
              </FieldRow>
            </FieldGroup>
            {made?.expires_at && (
              <p className={styles.muted}>
                The link works once and expires at{" "}
                <time dateTime={made.expires_at}>
                  {new Date(made.expires_at).toLocaleString("en-GB", {
                    dateStyle: "medium",
                    timeStyle: "short",
                  })}
                </time>
                .
              </p>
            )}
          </>
        ) : (
          <p>
            {anew
              ? `This makes a new link for ${name}. The link sent before stops working.`
              : `This makes a link ${name} uses to set a password and sign in.`}
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        {link ? (
          <Button
            kind="primary"
            onPress={() => {
              void copyText(link, shown.current, "link").then(setCopied);
            }}
          >
            {copied ? "Copied" : "Copy link"}
          </Button>
        ) : (
          <Button kind="primary" loading={pending} onPress={() => void issue()}>
            Create link
          </Button>
        )}
        <Button onPress={close} isDisabled={pending}>
          {link ? "Done" : "Cancel"}
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
