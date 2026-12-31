import { useRef, useState, type ReactNode } from "react";
import {
  queryOptions,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { Button } from "../ui/Button";
import { Select } from "../ui/Select";
import { FieldHelp } from "../ui/FieldHelp";
import { WriteError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { formErrors } from "../../lib/form-errors";
import { copyText } from "../../lib/copy";
import { useServices, type Services } from "../../lib/services";
import { useBeforeUnload } from "../../lib/unsaved";
import { notify } from "../Toasts";
import { FieldGroup, FieldRow } from "../views/FieldInput";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "../views/DialogFrame";
import { object, text } from "../views/Fields";
import { failedBefore, RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";
import { modelRoute, recordPath } from "../../api/model-path";

const PAGE = "page_size=100";
type Row = Record<string, unknown>;

function rows(page: unknown): Row[] {
  const results = object(page).results;
  return Array.isArray(results) ? results.map(object) : [];
}
function day(value: unknown) {
  return value
    ? new Date(text(value)).toLocaleDateString("en-GB", { dateStyle: "medium" })
    : "";
}
function allowed(row: Row, verb: string) {
  return object(object(row.actions)[verb]).allowed === true;
}

/** Runs one write behind a dialog: one request at a time, the dialog closes when it succeeds. */
function useWrite(done: () => void) {
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  return {
    pending,
    async run(write: () => Promise<void>, onError?: (error: unknown) => void) {
      if (busy.current) return;
      busy.current = true;
      setPending(true);
      try {
        await write();
        done();
      } catch (failure) {
        if (onError) onError(failure);
        else reportError(failure);
      } finally {
        busy.current = false;
        setPending(false);
      }
    },
  };
}

function Confirm({
  title,
  children,
  label,
  run,
  close,
}: {
  title: string;
  children: ReactNode;
  label: string;
  run: () => Promise<void>;
  close: () => void;
}) {
  const write = useWrite(close);
  return (
    <DialogShell swipeable={false} dismissable={!write.pending} close={close}>
      <DialogHeader title={title} close={close} disabled={write.pending} />
      <DialogBody>{children}</DialogBody>
      <DialogFooter>
        <Button
          kind="danger"
          loading={write.pending}
          onPress={() => void write.run(run)}
        >
          {label}
        </Button>
        <Button onPress={close} isDisabled={write.pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}

/** Issues a token. The secret lives in this dialog's state only: shown once, never put in the
 * query cache, gone when the dialog closes. */
function IssueToken({
  account,
  close,
  issued,
}: {
  account: Row;
  close: () => void;
  issued: () => Promise<void>;
}) {
  const { data } = useServices();
  const [secret, setSecret] = useState("");
  const [copied, setCopied] = useState(false);
  const shown = useRef<HTMLInputElement>(null);
  const write = useWrite(() => {});
  useBeforeUnload(() => Boolean(secret));
  const issue = () =>
    write.run(async () => {
      const result = await data.write<{ token: string }>(
        modelRoute("accounts.apitoken"),
        "POST",
        { service_account: Number(account.id) },
      );
      setSecret(result.token);
      await issued();
    });
  return (
    // the token is shown once: nothing but Done and the cross closes it
    <DialogShell dismissable={!write.pending && !secret} close={close}>
      <DialogHeader
        title="Issue token"
        close={close}
        disabled={write.pending}
      />
      <DialogBody>
        {secret ? (
          <>
            <p>
              Copy this token now. It is shown only once; after you close this
              window it cannot be shown again.
            </p>
            <FieldGroup>
              <FieldRow label="Token" htmlFor="sa-token">
                <input
                  ref={shown}
                  id="sa-token"
                  readOnly
                  value={secret}
                  onFocus={(event) => event.currentTarget.select()}
                />
              </FieldRow>
            </FieldGroup>
          </>
        ) : (
          <p>
            This makes a new token for {text(account.username)}. It stops
            working when it expires.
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
          <Button
            kind="primary"
            loading={write.pending}
            onPress={() => void issue()}
          >
            Issue
          </Button>
        )}
        <Button onPress={close} isDisabled={write.pending}>
          {secret ? "Done" : "Cancel"}
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}

function Tokens({
  account,
  ask,
}: {
  account: Row;
  ask: (dialog: Dialog) => void;
}) {
  const { data } = useServices();
  const id = text(account.id);
  const tokens = useQuery({
    queryKey: ["service-accounts", id, "tokens"],
    queryFn: () =>
      data.read<unknown>(
        `${modelRoute("accounts.apitoken")}?service_account=${id}&${PAGE}`,
      ),
  });
  const list = rows(tokens.data);
  return (
    <section aria-label={`Tokens of ${text(account.username)}`}>
      <h2>Tokens of {text(account.username)}</h2>
      {tokens.data ? (
        list.length === 0 ? (
          <p className={styles.muted}>No tokens yet.</p>
        ) : (
          <div
            className={styles.frame}
            role="region"
            aria-label="Tokens"
            tabIndex={0}
          >
            <table className={`${styles.table} ${styles.wideTable}`}>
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
                      <code>{text(token.prefix)}…</code>
                    </td>
                    <td>{day(token.created_at)}</td>
                    <td>{day(token.expires_at)}</td>
                    <td>{day(token.last_used_at) || "Never"}</td>
                    <td>{token.revoked_at ? "Revoked" : "Active"}</td>
                    <td>
                      {allowed(token, "revoke") && !token.revoked_at && (
                        <button
                          type="button"
                          className={styles.button}
                          data-kind="danger-soft"
                          onClick={() =>
                            ask({ kind: "revoke", account, token })
                          }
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
        )
      ) : (
        <RequestState
          error={tokens.error}
          asking={failedBefore(tokens)}
          retry={() => tokens.refetch()}
        />
      )}
      {account.is_active === true && (
        <p>
          <button
            type="button"
            className={styles.button}
            data-kind="secondary"
            onClick={() => ask({ kind: "issue", account })}
          >
            Issue token
          </button>
        </p>
      )}
    </section>
  );
}

type Dialog =
  | { kind: "create" }
  | { kind: "deactivate"; account: Row }
  | { kind: "issue"; account: Row }
  | { kind: "revoke"; account: Row; token: Row };

const FIELDS = new Set(["name", "owner"]);

function CreateAccount({
  owners,
  close,
  created,
}: {
  owners: { value: string; label: string }[];
  close: () => void;
  created: () => Promise<void>;
}) {
  const { data } = useServices();
  const [name, setName] = useState("");
  const [owner, setOwner] = useState("");
  const [errors, setErrors] = useState<Record<string, string[]>>({});
  const write = useWrite(close);
  const save = () =>
    write.run(
      async () => {
        await data.write(modelRoute("accounts.serviceaccount"), "POST", {
          name,
          owner: Number(owner),
        });
        await created();
        notify("Service account created.");
      },
      (failure) => {
        if (
          reportError(failure, { fields: true }) === "fields" &&
          failure instanceof WriteError
        ) {
          const { fields, alert } = formErrors(failure.detail, FIELDS);
          setErrors({ ...fields, ...(alert.length ? { alert } : {}) });
        }
      },
    );
  return (
    <DialogShell dismissable={!write.pending} close={close}>
      <DialogHeader
        title="New service account"
        close={close}
        disabled={write.pending}
      />
      <DialogBody>
        <FieldGroup>
          <FieldRow label="Name" htmlFor="sa-name" required>
            <input
              id="sa-name"
              value={name}
              required
              aria-invalid={Boolean(errors.name) || undefined}
              onChange={(event) => setName(event.target.value)}
            />
            {errors.name && (
              <FieldHelp id="sa-name-help" tone="error">
                {errors.name.join(" ")}
              </FieldHelp>
            )}
          </FieldRow>
          <FieldRow label="Owner" htmlFor="sa-owner" required>
            <Select
              id="sa-owner"
              label="Owner"
              required
              value={owner}
              onChange={setOwner}
              options={owners}
              invalid={Boolean(errors.owner)}
            />
            <FieldHelp
              id="sa-owner-help"
              tone={errors.owner ? "error" : "hint"}
            >
              {errors.owner?.join(" ") ??
                "The account can never do more than its owner."}
            </FieldHelp>
          </FieldRow>
        </FieldGroup>
        {errors.alert && <p role="alert">{errors.alert.join(" ")}</p>}
      </DialogBody>
      <DialogFooter>
        <Button
          kind="primary"
          loading={write.pending}
          isDisabled={name.trim() === "" || owner === ""}
          onPress={() => void save()}
        >
          Create
        </Button>
        <Button onPress={close} isDisabled={write.pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}

const accountsQuery = ({ data }: Pick<Services, "data">) =>
  queryOptions({
    queryKey: ["service-accounts", "list"],
    queryFn: () =>
      data.read<unknown>(`${modelRoute("accounts.serviceaccount")}?${PAGE}`),
    staleTime: 0,
  });
const ownersQuery = ({ data }: Pick<Services, "data">) =>
  queryOptions({
    queryKey: ["service-accounts", "owners"],
    queryFn: () =>
      data.read<unknown>(`${modelRoute("accounts.user")}?is_active=1&${PAGE}`),
  });
/** The reads the route loader makes before this page replaces the screen. */
export const queries = (
  services: Pick<Services, "data">,
  queryClient: QueryClient,
) => [
  queryClient.prefetchQuery(accountsQuery(services)),
  queryClient.prefetchQuery(ownersQuery(services)),
];

/** Settings, Service accounts (administrators only): machine accounts and their tokens. */
export default function ServiceAccounts() {
  const { data } = useServices();
  const queryClient = useQueryClient();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const accounts = useQuery({
    ...accountsQuery({ data }),
    retryOnMount: false,
  });
  const people = useQuery({ ...ownersQuery({ data }), retryOnMount: false });
  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: ["service-accounts"] });
  const owners = rows(people.data).map((row) => ({
    value: text(row.id),
    label: text(row.display_name),
  }));
  const ownerName = (id: unknown) =>
    owners.find((owner) => owner.value === text(id))?.label ?? "";
  if (!accounts.data)
    return (
      <section>
        <div className={styles.sheet}>
          <RequestState
            error={accounts.error}
            retry={() => void accounts.refetch()}
          />
        </div>
      </section>
    );
  const list = rows(accounts.data);
  const current = list.find((row) => text(row.id) === selected);
  return (
    // The sheet pads its sections, not itself.
    <div className={styles.sheet}>
      <section>
        {list.length === 0 ? (
          <p className={styles.muted}>
            No service accounts yet. A service account lets a script or an agent
            use the API with a token.
          </p>
        ) : (
          <div
            className={styles.frame}
            role="region"
            aria-label="Service accounts"
            tabIndex={0}
          >
            <table className={`${styles.table} ${styles.wideTable}`}>
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">Owner</th>
                  <th scope="col">Status</th>
                  <th scope="col">Created</th>
                  <th scope="col" className={styles.twoButtons}>
                    <span className={styles.sr}>Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {list.map((account) => (
                  <tr key={text(account.id)}>
                    <td>{text(account.username)}</td>
                    <td>{ownerName(account.service_account_owner)}</td>
                    <td>{account.is_active ? "Active" : "Inactive"}</td>
                    <td>{day(account.date_joined)}</td>
                    <td className={styles.twoButtons}>
                      <button
                        type="button"
                        className={styles.button}
                        aria-pressed={selected === text(account.id)}
                        onClick={() =>
                          setSelected(
                            selected === text(account.id)
                              ? null
                              : text(account.id),
                          )
                        }
                      >
                        Tokens
                      </button>{" "}
                      {allowed(account, "deactivate") &&
                        account.is_active === true && (
                          <button
                            type="button"
                            className={styles.button}
                            data-kind="danger-soft"
                            onClick={() =>
                              setDialog({ kind: "deactivate", account })
                            }
                          >
                            Deactivate
                          </button>
                        )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p>
          <button
            type="button"
            className={styles.button}
            data-kind="primary"
            onClick={() => setDialog({ kind: "create" })}
          >
            New service account
          </button>
        </p>
        {current && <Tokens account={current} ask={setDialog} />}
        {dialog?.kind === "create" && (
          <CreateAccount
            owners={owners}
            close={() => setDialog(null)}
            created={refresh}
          />
        )}
        {dialog?.kind === "deactivate" && (
          <Confirm
            title={`Deactivate ${text(dialog.account.username)}?`}
            label="Deactivate"
            close={() => setDialog(null)}
            run={async () => {
              await data.write(
                recordPath(
                  modelRoute("accounts.serviceaccount"),
                  text(dialog.account.id),
                  "deactivate",
                ),
                "POST",
              );
              await refresh();
              notify(`${text(dialog.account.username)} was deactivated.`);
            }}
          >
            <p>Its tokens stop working straight away. This cannot be undone.</p>
          </Confirm>
        )}
        {dialog?.kind === "issue" && (
          <IssueToken
            account={dialog.account}
            close={() => setDialog(null)}
            issued={refresh}
          />
        )}
        {dialog?.kind === "revoke" && (
          <Confirm
            title="Revoke token?"
            label="Revoke"
            close={() => setDialog(null)}
            run={async () => {
              await data.write(
                recordPath(
                  modelRoute("accounts.apitoken"),
                  text(dialog.token.id),
                ),
                "DELETE",
              );
              await refresh();
              notify("Token was revoked.");
            }}
          >
            <p>
              Anything using {text(dialog.token.prefix)}… stops working straight
              away.
            </p>
          </Confirm>
        )}
      </section>
    </div>
  );
}
