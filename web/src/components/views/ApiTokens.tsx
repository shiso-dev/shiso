import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "../ui/Button";
import { modelRoute, recordPath } from "../../api/model-path";
import { copyText } from "../../lib/copy";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import { useBeforeUnload } from "../../lib/unsaved";
import type { Look, RecordData } from "../../lib/view-types";
import { notify } from "../Toasts";
import ConfirmDialog from "./ConfirmDialog";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FieldGroup, FieldRow } from "./FieldInput";
import { object, Status, text, Time, type FieldProps } from "./Fields";
import { failedBefore, RequestState } from "./RequestState";
import styles from "./Views.module.css";
import layout from "./MobileRows.module.css";

type Row = Record<string, unknown>;

/** The server's words for a token that still is, or again becomes, of use. */
const REVOCABLE = new Set(["Active", "Owner inactive"]);

function day(value: unknown) {
  return value
    ? new Date(text(value)).toLocaleDateString("en-GB", { dateStyle: "medium" })
    : "";
}

/** Issues a token. The secret lives in this dialog's state only: shown once, never put in the
 * query cache, gone when the dialog closes. */
function IssueToken({
  account,
  close,
  issued,
}: {
  account: RecordData;
  close: () => void;
  issued: () => Promise<void>;
}) {
  const { data } = useServices();
  const [secret, setSecret] = useState("");
  const [expires, setExpires] = useState("");
  const [copied, setCopied] = useState(false);
  const [asking, setAsking] = useState(false);
  const shown = useRef<HTMLTextAreaElement>(null);
  useBeforeUnload(() => Boolean(secret));
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  async function issue() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      const result = await data.write<{ token: string; expires_at: string }>(
        modelRoute("accounts.apitoken"),
        "POST",
        { service_account: Number(account.id) },
      );
      setSecret(result.token);
      setExpires(result.expires_at);
      await issued();
    } catch (failure) {
      reportError(failure);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const leave = () => (secret && !copied ? setAsking(true) : close());
  return (
    // the token is shown once: nothing but Done and the cross closes it
    <DialogShell dismissable={!pending && !secret} close={close}>
      <DialogHeader title="Issue token" close={leave} disabled={pending} />
      <DialogBody>
        {secret ? (
          <>
            <p>
              Copy this token now. It is shown only once; after you close this
              window it cannot be shown again.
            </p>
            <p>
              Send it with every request as{" "}
              <code>Authorization: Bearer &lt;token&gt;</code>. If you lose it,
              revoke it and issue a new one.
            </p>
            <FieldGroup>
              <FieldRow label="Token" htmlFor="api-token">
                <textarea
                  ref={shown}
                  id="api-token"
                  className={styles.secret}
                  rows={2}
                  readOnly
                  value={secret}
                  onFocus={(event) => event.currentTarget.select()}
                  // a part of the token is not the token: the window still asks
                  onCopy={({ currentTarget: field }) => {
                    if (
                      field.selectionStart === 0 &&
                      field.selectionEnd === field.value.length
                    )
                      setCopied(true);
                  }}
                />
              </FieldRow>
            </FieldGroup>
            <p>Works until {day(expires)}.</p>
          </>
        ) : (
          <p>
            This makes a new token for {text(account.name)}. The next window
            shows the token once, and until when it works.
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        {secret ? (
          <Button
            kind="primary"
            onPress={() => {
              void copyText(secret, shown.current, "token").then(setCopied);
            }}
          >
            {copied ? "Copied" : "Copy token"}
          </Button>
        ) : (
          <Button kind="primary" loading={pending} onPress={() => void issue()}>
            Issue
          </Button>
        )}
        <Button onPress={leave} isDisabled={pending}>
          {secret ? "Done" : "Cancel"}
        </Button>
      </DialogFooter>
      {asking && (
        <ConfirmDialog
          words={{
            title: "Close without copying the token?",
            subject: "",
            toast: "",
          }}
          label="Close anyway"
          sentence="It cannot be shown again."
          destructive
          close={() => setAsking(false)}
          confirm={async () => close()}
        />
      )}
    </DialogShell>
  );
}

/** The `api_tokens` widget: a service account's tokens, each with Revoke, and Issue token. */
export default function ApiTokens({ record }: FieldProps) {
  const { data } = useServices();
  const queryClient = useQueryClient();
  const [issuing, setIssuing] = useState(false);
  const [revoking, setRevoking] = useState<Row | null>(null);
  const queryKey = ["service-accounts", String(record.id), "tokens"];
  const tokens = useQuery({
    queryKey,
    queryFn: () =>
      data.read<unknown>(
        `${modelRoute("accounts.apitoken")}?service_account=${record.id}&page_size=100&ordering=-id`,
      ),
  });
  // the history gets a line for each token
  const changed = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey }),
      queryClient.invalidateQueries({ queryKey: ["chatter"] }),
    ]).then(() => {});
  const results = object(tokens.data).results;
  const list = Array.isArray(results) ? results.map(object) : [];
  const total = Number(object(tokens.data).count);
  const grants = Array.isArray(record.grants) ? record.grants : null;
  const noAccess = grants?.every((line) => object(line).expired === true);
  const ownerGone = record.status === "Owner inactive";
  return (
    <div>
      {!tokens.data ? (
        <RequestState
          error={tokens.error}
          asking={failedBefore(tokens)}
          retry={() => tokens.refetch()}
        />
      ) : list.length === 0 ? (
        <p className={styles.muted}>No tokens.</p>
      ) : (
        <div
          className={`${styles.frame} ${layout.stacked}`}
          role="region"
          aria-label="Tokens"
          tabIndex={0}
        >
          <table className={`${styles.table} ${styles.lineTable}`}>
            <caption className={styles.sr}>Tokens</caption>
            <thead>
              <tr>
                <th scope="col">Token</th>
                <th scope="col">Created</th>
                <th scope="col">Expires</th>
                <th scope="col">Last used</th>
                <th scope="col">Status</th>
                <th scope="col">
                  <span className={styles.sr}>Revoke</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {list.map((token) => (
                <tr key={text(token.id)}>
                  <td>
                    <span className="phone-label">Token</span>
                    <code>{text(token.prefix)}…</code>
                  </td>
                  <td>
                    <span className="phone-label">Created</span>
                    <Time value={token.created_at} />
                  </td>
                  <td>
                    <span className="phone-label">Expires</span>
                    <Time value={token.expires_at} />
                  </td>
                  <td>
                    <span className="phone-label">Last used</span>
                    {token.last_used_at ? (
                      <Time value={token.last_used_at} />
                    ) : (
                      "Never"
                    )}
                  </td>
                  <td>
                    <span className="phone-label">Status</span>
                    <Status
                      value={token.status}
                      look={token.status_look as Look | undefined}
                    />
                    {token.status === "Revoked" && token.revoked_at ? (
                      <>
                        {" "}
                        <span className={styles.oneLine}>
                          <Time value={token.revoked_at} detail />
                        </span>
                      </>
                    ) : null}
                  </td>
                  <td>
                    {object(object(token.actions).revoke).allowed === true &&
                      REVOCABLE.has(text(token.status)) && (
                        <button
                          type="button"
                          className={styles.button}
                          data-kind="danger-soft"
                          onClick={() => setRevoking(token)}
                        >
                          Revoke
                        </button>
                      )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {total > list.length && (
        <p className={styles.muted}>
          {list.length} of {total}
        </p>
      )}
      {ownerGone ? (
        <p>
          The owner is inactive, so this account does nothing. Reactivate the
          owner, or create a new account with another owner.
        </p>
      ) : (
        record.is_active === true &&
        noAccess && (
          <p>
            {grants?.length
              ? "The access of this account has expired. Grant it again under Access."
              : "This account has no access yet. Give it a role under Access."}
          </p>
        )
      )}
      {record.is_active === true && !ownerGone && (
        <p>
          <button
            type="button"
            className={styles.button}
            data-kind="secondary"
            onClick={() => setIssuing(true)}
          >
            Issue token
          </button>
        </p>
      )}
      {issuing && (
        <IssueToken
          account={record}
          close={() => setIssuing(false)}
          issued={changed}
        />
      )}
      {revoking && (
        <ConfirmDialog
          words={{ title: "Revoke token?", subject: "", toast: "" }}
          label="Revoke"
          sentence={`Anything using ${text(revoking.prefix)}… stops working straight away.`}
          destructive
          close={() => setRevoking(null)}
          confirm={async () => {
            await data.write(
              recordPath(modelRoute("accounts.apitoken"), text(revoking.id)),
              "DELETE",
            );
            await changed();
            notify("Token was revoked.");
          }}
        />
      )}
    </div>
  );
}
