import { useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "../ui/Button";
import { Select } from "../ui/Select";
import { FieldHelp } from "../ui/FieldHelp";
import { readJSON, WriteError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { formErrors } from "../../lib/form-errors";
import { useServices } from "../../lib/services";
import { notify } from "../Toasts";
import { FieldGroup, FieldRow } from "./FieldInput";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { object, Status, text, type FieldProps } from "./Fields";
import { rowName } from "./ReferencePicker";
import PermissionsSection from "./PermissionsSection";
import styles from "./Views.module.css";
import layout from "./MobileRows.module.css";
import { modelRoute, recordPath } from "../../api/model-path";

const ADMINISTRATOR = "administrator";
const SCOPES = [
  {
    value: "client",
    label: "One client",
    noun: "Client",
    path: "tenancy.client",
  },
  {
    value: "project",
    label: "One project",
    noun: "Project",
    path: "tenancy.project",
  },
  {
    value: "environment",
    label: "One environment",
    noun: "Environment",
    path: "tenancy.environment",
  },
] as const;
// A place with no record to pick: the line reaches only what the person adds.
const ONLY_ADDED = {
  value: "only_added",
  label: "Only what they add",
  description:
    "Reaches no client or project until they add one, then gives this role on it. Needs the permission Add clients and projects.",
};
const EXPIRED = { label: "Expired", tone: "neutral", icon: "clock" } as const;
const FIELDS = new Set([
  "role",
  "client",
  "project",
  "environment",
  "expires_at",
]);
// shortcut: the shared Select does not search the server, so only the first 100 clients, projects or environments are offered; upgrade when the Select gains server search.
const PICK = 100;

interface Named {
  value: string;
  label: string;
}
function options(page: unknown, value: string, label: string): Named[] {
  const results = object(page).results;
  return Array.isArray(results)
    ? results.map((row) => ({
        value: text(object(row)[value]),
        label: text(object(row)[label]),
      }))
    : [];
}

function useInvalidate() {
  const queryClient = useQueryClient();
  return () =>
    queryClient.invalidateQueries({
      predicate: (query) => query.queryKey[0] !== "views",
    });
}

/** Whether this line lets the person add clients and projects, as their permissions read it. A
 * service account never adds, and an administrator gets no line for what they add. */
function letsAdd(
  person: Record<string, unknown>,
  grant: Record<string, unknown>,
) {
  const rows = Array.isArray(person.permissions) ? person.permissions : [];
  const lines = rows
    .map(object)
    .find((row) => row.capability === "add_clients")?.lines;
  return (
    !("service_account_owner" in person) &&
    grant.role !== ADMINISTRATOR &&
    Array.isArray(lines) &&
    lines
      .map(object)
      .some((line) => line.grant === grant.id && line.effective_level === "all")
  );
}

function RevokeLine({
  grant,
  adds,
  close,
}: {
  grant: Record<string, unknown>;
  adds: boolean;
  close: () => void;
}) {
  const { data } = useServices();
  const invalidate = useInvalidate();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  async function revoke() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      await data.write(
        recordPath(modelRoute("accounts.grant"), text(grant.id)),
        "DELETE",
      );
      await invalidate();
      notify(`${text(grant.role_name)} access was revoked.`);
      close();
    } catch (failure) {
      reportError(failure);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return (
    <DialogShell swipeable={false} dismissable={!pending} close={close}>
      <DialogHeader
        title={`Revoke ${text(grant.role_name)} access?`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        <p>
          {grant.expired === true
            ? "This access has already expired. Revoke removes it from the list."
            : `${text(grant.user_display_name)} ${
                !grant.only_added
                  ? `loses the ${text(grant.role_name)} role for ${text(grant.scope_label)} straight away`
                  : adds
                    ? "can no longer add clients and projects through this line"
                    : `loses the ${text(grant.role_name)} role on this line straight away`
              }. You can grant it again later.`}
        </p>
        {adds && (
          <p className={styles.muted}>
            Access to what they added stays on its own line until revoked.
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        <Button kind="danger" loading={pending} onPress={() => void revoke()}>
          Revoke
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}

function GrantDialog({
  person,
  close,
}: {
  person: Record<string, unknown>;
  close: () => void;
}) {
  const { data } = useServices();
  const invalidate = useInvalidate();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [role, setRole] = useState("");
  const [scope, setScope] = useState("");
  const [target, setTarget] = useState("");
  const [expires, setExpires] = useState("");
  const [errors, setErrors] = useState<Record<string, string[]>>({});
  const roles = useQuery({
    queryKey: ["access", "roles"],
    queryFn: () => readJSON<unknown>("/api/v1/roles?page_size=100"),
  });
  // A service account can never hold the administrator role, nor add anything.
  const service = "service_account_owner" in person;
  const offered = options(roles.data, "key", "name").filter(
    (option) => !(service && option.value === ADMINISTRATOR),
  );
  const places = service ? SCOPES : [...SCOPES, ONLY_ADDED];
  // The administrator role is granted without a limit; every other role needs one.
  const everything = role === ADMINISTRATOR;
  const kind = everything ? undefined : SCOPES.find((s) => s.value === scope);
  const onlyAdded = !everything && scope === ONLY_ADDED.value;
  const targets = useQuery({
    queryKey: ["access", kind?.path],
    queryFn: () =>
      readJSON<unknown>(`${modelRoute(kind?.path ?? "")}?page_size=${PICK}`),
    enabled: Boolean(kind),
  });
  async function grant() {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      await data.write(modelRoute("accounts.grant"), "POST", {
        user: Number(person.id),
        role,
        ...(kind && target ? { [kind.value]: Number(target) } : {}),
        ...(onlyAdded ? { only_added: true } : {}),
        ...(expires
          ? { expires_at: new Date(`${expires}T23:59:59`).toISOString() }
          : {}),
      });
      await invalidate();
      notify(`Access granted to ${rowName(person)}.`);
      close();
    } catch (failure) {
      if (
        reportError(failure, { fields: true }) === "fields" &&
        failure instanceof WriteError
      ) {
        const { fields, alert } = formErrors(failure.detail, FIELDS);
        setErrors({ ...fields, ...(alert.length ? { alert } : {}) });
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const ready =
    role !== "" && (everything || onlyAdded || (kind && target !== ""));
  // a list that did not load says why, where its own errors stand
  const unread: Record<string, string | undefined> = {
    role: roles.error?.message,
    ...(kind ? { [kind.value]: targets.error?.message } : {}),
  };
  const problem = (field: string) => errors[field]?.join(" ") ?? unread[field];
  const row = (
    id: string,
    label: string,
    control: ReactNode,
    field: string,
  ) => (
    <FieldRow label={label} htmlFor={id}>
      {control}
      {problem(field) && (
        <FieldHelp id={`${id}-help`} tone="error">
          {problem(field)}
        </FieldHelp>
      )}
    </FieldRow>
  );
  return (
    <DialogShell dismissable={!pending} close={close}>
      <DialogHeader
        title={`Grant access to ${rowName(person)}`}
        close={close}
        disabled={pending}
      />
      <DialogBody>
        <FieldGroup>
          {row(
            "grant-role",
            "Role",
            <Select
              id="grant-role"
              label="Role"
              value={role}
              onChange={(value) => {
                setRole(value);
                setTarget("");
              }}
              options={offered}
              invalid={Boolean(errors.role)}
              busy={roles.isPending}
              disabled={roles.isPending}
            />,
            "role",
          )}
          {!everything &&
            row(
              "grant-scope",
              "Limited to",
              <Select
                id="grant-scope"
                label="Limited to"
                value={scope}
                onChange={(value) => {
                  setScope(value);
                  setTarget("");
                }}
                options={places.map((place) => ({
                  value: place.value,
                  label: place.label,
                  description:
                    "description" in place ? place.description : undefined,
                }))}
              />,
              "scope",
            )}
          {kind &&
            row(
              "grant-target",
              kind.noun,
              <Select
                id="grant-target"
                label={kind.noun}
                value={target}
                onChange={setTarget}
                options={options(targets.data, "id", "name")}
                invalid={Boolean(errors[kind.value])}
                busy={targets.isPending}
                disabled={targets.isPending}
              />,
              kind.value,
            )}
          {row(
            "grant-expires",
            "Expires",
            <input
              id="grant-expires"
              type="date"
              value={expires}
              min={new Date().toISOString().slice(0, 10)}
              aria-invalid={Boolean(errors.expires_at) || undefined}
              onChange={(event) => setExpires(event.target.value)}
            />,
            "expires_at",
          )}
        </FieldGroup>
        {errors.alert && <p role="alert">{errors.alert.join(" ")}</p>}
      </DialogBody>
      <DialogFooter>
        <Button
          kind="primary"
          loading={pending}
          isDisabled={!ready}
          onPress={() => void grant()}
        >
          Grant access
        </Button>
        <Button onPress={close} isDisabled={pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}

function Grants({ value, record }: FieldProps) {
  const [dialog, setDialog] = useState<
    | { kind: "grant" }
    | { kind: "revoke"; grant: Record<string, unknown> }
    | null
  >(null);
  if (String(record.id) === "new" || !Array.isArray(value)) return null;
  const lines = value.map(object);
  // Nothing new for a service account that is switched off, or whose owner is: the server refuses it.
  const off =
    "service_account_owner" in record &&
    (record.is_active === false || record.status === "Owner inactive");
  return (
    <div>
      {lines.length === 0 ? (
        <p className={styles.muted}>No access yet.</p>
      ) : (
        <div
          className={`${styles.frame} ${layout.stacked}`}
          role="region"
          aria-label="Access"
          tabIndex={0}
        >
          <table className={`${styles.table} ${styles.lineTable}`}>
            <caption className={styles.sr}>Access</caption>
            <thead>
              <tr>
                <th scope="col">Role</th>
                <th scope="col">Limited to</th>
                <th scope="col">Expires</th>
                <th scope="col">
                  <span className={styles.sr}>Revoke</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {lines.map((line) => {
                const state = object(object(line.actions).delete);
                const reasonId = `revoke-${text(line.id)}-reason`;
                return (
                  <tr key={text(line.id)}>
                    <td>
                      <span className="phone-label">Role</span>
                      {text(line.role_name)}
                    </td>
                    <td>
                      <span className="phone-label">Limited to</span>
                      {text(line.scope_label)}
                    </td>
                    <td>
                      <span className="phone-label">Expires</span>
                      {line.expires_at
                        ? new Date(text(line.expires_at)).toLocaleDateString(
                            "en-GB",
                            { dateStyle: "medium" },
                          )
                        : "Never"}
                      {line.expired === true && (
                        <>
                          {" "}
                          <Status value="Expired" look={EXPIRED} />
                        </>
                      )}
                    </td>
                    <td>
                      {!state.hidden && (
                        <>
                          <button
                            type="button"
                            className={styles.button}
                            data-kind="danger-soft"
                            aria-disabled={state.allowed !== true}
                            aria-describedby={
                              state.allowed ? undefined : reasonId
                            }
                            onClick={() => {
                              if (state.allowed === true)
                                setDialog({ kind: "revoke", grant: line });
                            }}
                          >
                            Revoke
                          </button>
                          {state.allowed !== true && (
                            <p
                              className={styles.reason}
                              id={reasonId}
                              role="tooltip"
                            >
                              {text(state.reason) || "This cannot be revoked."}
                            </p>
                          )}
                        </>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {!off && (
        <p>
          <button
            type="button"
            className={styles.button}
            data-kind="secondary"
            onClick={() => setDialog({ kind: "grant" })}
          >
            Grant access
          </button>
        </p>
      )}
      {dialog?.kind === "grant" && (
        <GrantDialog person={record} close={() => setDialog(null)} />
      )}
      {dialog?.kind === "revoke" && (
        <RevokeLine
          grant={dialog.grant}
          adds={letsAdd(record, dialog.grant)}
          close={() => setDialog(null)}
        />
      )}
    </div>
  );
}

/** The `access` widget draws a person's access lines, or their permissions (`permissions` field):
 * both live in this one lazy chunk so the list path pays nothing for the second. */
export default function AccessGrants(props: FieldProps) {
  return props.node.field === "permissions" ? (
    <PermissionsSection {...props} />
  ) : (
    <Grants {...props} />
  );
}
