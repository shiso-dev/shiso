import { reportError } from "../../lib/error-routing";
import { useRef, useState, type RefObject } from "react";
import { Button } from "../ui/Button";
import { writeJSON } from "../../api/client";
import { copyText } from "../../lib/copy";
import { useServices } from "../../lib/services";
import { useBeforeUnload } from "../../lib/unsaved";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
} from "../../lib/view-types";
import { notify } from "../Toasts";
import { text } from "./Fields";
import DialogForm from "./DialogForm";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import styles from "./Views.module.css";
import { recordPath } from "../../api/model-path";

interface Issued {
  token: string;
  expires_at: string;
  platform_url: string;
  /** The public key the installer checks the release signature against (one, or two joined by a comma). */
  release_key: string | null;
}

/** Add server: the engine's create form, then the one-line install command (decision 0029:
 * the token is pasted at the installer's prompt, never put on a command line). */
export default function AddServer({
  config,
  metadata,
  close,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  close: () => void;
}) {
  const { startData } = useServices();
  const guard = useRef(() => true);
  const [host, setHost] = useState<RecordData | null>(null);
  const [issued, setIssued] = useState<Issued | null>(null);
  const [failed, setFailed] = useState(false);
  const [pending, setPending] = useState(false);
  async function issue(record: RecordData) {
    setPending(true);
    setFailed(false);
    try {
      setIssued(
        await writeJSON<Issued>(
          recordPath(config.endpoint, record.id, "enrollment-tokens"),
          "POST",
          startData.csrf_token,
        ),
      );
    } catch (failure) {
      setFailed(true);
      reportError(failure);
    } finally {
      setPending(false);
    }
  }
  const command = issued
    ? `curl -fsSL ${issued.platform_url}/agent/v1/install.sh | sudo sh -s -- --url ${issued.platform_url}${issued.release_key ? ` --release-key ${issued.release_key}` : ""}`
    : "";
  useBeforeUnload(() => Boolean(issued));
  const commandShown = useRef<HTMLElement>(null);
  const tokenShown = useRef<HTMLElement>(null);
  async function copy(
    value: string,
    shown: RefObject<HTMLElement | null>,
    what: string,
  ) {
    if (await copyText(value, shown.current, what.toLowerCase()))
      notify(`${what} copied.`);
  }
  // the form asks about unsaved input; after it there is none
  const leave = host
    ? close
    : () => {
        if (guard.current()) close();
      };
  return (
    <DialogShell
      // a token on screen is shown once; without one the window closes as every other
      dismissable={!host || failed}
      close={leave}
      description={
        host ? undefined : "Fields marked with an asterisk are required."
      }
    >
      {!host ? (
        <>
          <DialogHeader title="Add server" close={leave} />
          <DialogForm
            config={config}
            metadata={metadata}
            closeGuard={guard}
            cancel={close}
            saved={(record) => {
              setHost(record);
              void issue(record);
            }}
          />
        </>
      ) : (
        <>
          <DialogHeader
            title={`Install the agent on ${text(host.name)}`}
            close={close}
          />
          <DialogBody>
            {issued ? (
              <>
                <p>Run this on the server as root:</p>
                <div className={styles.command}>
                  <code ref={commandShown} data-install-command>
                    {command}
                  </code>
                  <Button
                    onPress={() => void copy(command, commandShown, "Command")}
                  >
                    Copy command
                  </Button>
                </div>
                <p>
                  The installer asks for this token. Paste it at the prompt:
                </p>
                <div className={styles.command}>
                  <code ref={tokenShown} data-install-token>
                    {issued.token}
                  </code>
                  <Button
                    onPress={() => void copy(issued.token, tokenShown, "Token")}
                  >
                    Copy token
                  </Button>
                </div>
                <p className={styles.muted}>
                  The token works once and expires at{" "}
                  <time dateTime={issued.expires_at}>
                    {new Date(issued.expires_at).toLocaleTimeString("en-GB", {
                      timeStyle: "short",
                    })}
                  </time>
                  . It is not shown again.
                </p>
              </>
            ) : (
              <p role="status">
                {failed
                  ? "No install token was created."
                  : "Creating the install token…"}
              </p>
            )}
          </DialogBody>
          <DialogFooter>
            <Button kind="primary" onPress={close}>
              Done
            </Button>
            {failed && (
              <Button isDisabled={pending} onPress={() => void issue(host)}>
                Try again
              </Button>
            )}
          </DialogFooter>
        </>
      )}
    </DialogShell>
  );
}
