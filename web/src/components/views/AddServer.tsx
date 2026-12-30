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
  /** SHISO's key for orders: with it the installer asks for the yes of the server's admin. */
  approval_key: string | null;
}

export function installCommand(
  issued: Pick<Issued, "platform_url" | "release_key" | "approval_key">,
) {
  const { platform_url: url, release_key, approval_key } = issued;
  const keys = Object.entries({ release: release_key, approval: approval_key })
    .map(([name, key]) => (key ? ` --${name}-key ${key}` : ""))
    .join("");
  return `curl -fsSL ${url}/agent/v1/install.sh | sudo sh -s -- --url ${url}${keys}`;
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
  const command = issued ? installCommand(issued) : "";
  async function copy(value: string, what: string) {
    try {
      await navigator.clipboard.writeText(value);
      notify(`${what} copied.`);
    } catch {
      notify(
        `Could not copy the ${what.toLowerCase()}. Select it and copy.`,
        "error",
      );
    }
  }
  return (
    <DialogShell
      dismissable={!host}
      close={() => {
        if (guard.current()) close();
      }}
      description={
        host ? undefined : "Fields marked with an asterisk are required."
      }
    >
      {!host ? (
        <>
          <DialogHeader
            title="Add server"
            close={() => {
              if (guard.current()) close();
            }}
          />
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
                  <code data-install-command>{command}</code>
                  <Button onPress={() => void copy(command, "Command")}>
                    Copy command
                  </Button>
                </div>
                <p>
                  The installer asks for this token. Paste it at the prompt:
                </p>
                <div className={styles.command}>
                  <code data-install-token>{issued.token}</code>
                  <Button onPress={() => void copy(issued.token, "Token")}>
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
