import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Button } from "../ui/Button";
import { FieldHelp } from "../ui/FieldHelp";
import { ApiError, WriteError } from "../../api/client";
import { dialogInfo, reportError, routeError } from "../../lib/error-routing";
import { formErrors } from "../../lib/form-errors";
import { useServices } from "../../lib/services";
import type { RecordData } from "../../lib/view-types";
import { notify } from "../Toasts";
import { FieldGroup, FieldRow } from "./FieldInput";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { object, ProductionSign, text } from "./Fields";
import { RecordLink } from "./RecordLink";
import ServerSaid from "./ServerSaid";
import { modelRoute, recordPath } from "../../api/model-path";
import styles from "./Views.module.css";

/** Per verb: the title, the button, the one text the server needs, and the toast. */
const VERBS: Record<
  string,
  {
    title: string;
    button: string;
    field?: "reason" | "note";
    /** The text may stay empty. */
    optional?: boolean;
    /** What it does, where no field says it. */
    says?: string;
    done: string;
    danger?: boolean;
  }
> = {
  approve: {
    title: "Approve operation",
    button: "Approve",
    done: "Operation approved.",
  },
  reject: {
    title: "Reject operation",
    button: "Reject",
    field: "reason",
    done: "Operation rejected.",
    danger: true,
  },
  revise: {
    title: "Revise operation",
    button: "Send for approval",
    says: "SHISO makes the plan again from what it knows now. If the plan changed, it goes for approval again and earlier approvals no longer count. If it did not, nothing changes.",
    done: "Plan made again.",
  },
  cancel: {
    title: "Cancel operation",
    button: "Cancel operation",
    field: "reason",
    done: "Operation cancelled.",
    danger: true,
  },
  deal_with: {
    title: "Mark as dealt with",
    button: "Dealt with",
    field: "note",
    optional: true,
    says: "This takes it off Attention for everybody. The operation keeps its state, and what it blocks stays blocked. Your note is shown on this page.",
    done: "Taken off Attention.",
  },
  acknowledge: {
    title: "Acknowledge incident",
    button: "Acknowledge",
    field: "note",
    done: "Incident acknowledged.",
  },
  fail: {
    title: "Close as failed",
    button: "Close as failed",
    field: "note",
    done: "Operation closed as failed.",
    danger: true,
  },
};
const LABELS = { reason: "Reason", note: "Note" };

/** Runs one write behind a dialog; a refusal stays in the dialog, in the server's words. */
function useSend(
  done: () => void,
  success: string | ((answer: unknown) => string),
) {
  const { data, queryClient } = useServices();
  const busy = useRef(false);
  const reread = () =>
    queryClient.invalidateQueries({
      predicate: (query) => query.queryKey[0] !== "views",
    });
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState("");
  const [codeProblem, setCodeProblem] = useState("");
  /** `stays`: a refusal stays in the window too, not only an error on a field. */
  async function send(path: string, body: unknown, stays = false) {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setProblem("");
    setCodeProblem("");
    try {
      const answer: unknown = await data.write(path, "POST", body);
      notify(typeof success === "string" ? success : success(answer));
      await reread();
      done();
    } catch (failure) {
      if (stays && routeError(failure, { fields: true }) === "message")
        setProblem(dialogInfo(failure, "message").message);
      else if (
        reportError(failure, { fields: true }) === "fields" &&
        failure instanceof WriteError
      ) {
        const { fields: byField, alert } = formErrors(
          failure.detail,
          new Set(["reason", "note", "resource", "code"]),
        );
        const { code, ...others } = byField;
        setCodeProblem((code ?? []).join(" "));
        setProblem([...alert, ...Object.values(others).flat()].join(" "));
      }
      // too late: what the window asked about is not so any more
      if (!stays && failure instanceof ApiError && failure.status === 409) {
        done();
        await reread();
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  const clearCode = () => setCodeProblem("");
  return { pending, problem, codeProblem, clearCode, send };
}

/** The body and footer of a window: Enter in a one-line field sends it, as its button does. */
function WindowForm({
  submit,
  children,
}: {
  submit: () => void;
  children: ReactNode;
}) {
  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      {children}
    </form>
  );
}

/** Which operation and where; approving also says, in the server's words, whom else it affects.
 * Rows of the window's one list, so every label and value starts at the same place. */
function Targets({ record, verb }: { record: RecordData; verb: string }) {
  const targets = Array.isArray(record.targets) ? record.targets : [];
  const others = Array.isArray(record.also_affects) ? record.also_affects : [];
  const production = Array.isArray(record.also_affects_production)
    ? record.also_affects_production
    : [];
  // the environment says more than the server, which the title already names
  const environment = Array.isArray(record.environment)
    ? record.environment
    : null;
  return (
    <>
      {verb !== "acknowledge" && text(record.title) && (
        <FieldRow label="Operation" field={false}>
          <span>{text(record.title)}</span>
        </FieldRow>
      )}
      <FieldRow
        label={environment ? "Environment" : "Applies to"}
        field={false}
      >
        {(environment ?? targets).map((item, index) => {
          const target = object(item);
          return (
            <span key={index}>
              {index > 0 && ", "}
              {target.production === true && <ProductionSign />}
              {environment ? (
                <RecordLink
                  to={`/environments/${text(target.id)}`}
                  label={text(target.name)}
                />
              ) : (
                <span>{text(target.name) || "Target"}</span>
              )}
            </span>
          );
        })}
      </FieldRow>
      {verb === "approve" && others.length > 0 && (
        <FieldRow label="Also affects" field={false}>
          <ul
            className={styles.affects}
            data-signed={production.length > 0 || undefined}
          >
            {others.map((other, index) => (
              <li key={index}>
                {production.includes(other) && <ProductionSign />}
                <span>{text(other)}</span>
              </li>
            ))}
          </ul>
        </FieldRow>
      )}
    </>
  );
}

/** Approve, reject, revise, cancel and close as failed: the target first, then the one text the
 * server requires. Loaded with the operation detail, never with the list. */
export default function OperationDialog({
  verb,
  record,
  endpoint = modelRoute("operations.operation"),
  close,
}: {
  verb: string;
  record: RecordData;
  /** The model's endpoint; operations unless the verb belongs to another model. */
  endpoint?: string;
  close: () => void;
}) {
  const config = VERBS[verb];
  const [value, setValue] = useState("");
  const [missing, setMissing] = useState("");
  const [code, setCode] = useState("");
  // a set-up on a server is approved only with root's text on the screen
  const [read, setRead] = useState(false);
  const toRead =
    verb === "approve" && record.action_type === "core.setup.apply";
  const write = useSend(close, (answer) => {
    // of "Dealt with": an incident's row stands for the operation, and goes at its next check
    if (object(answer).covered)
      return "Dealt with. Its incident closes within some minutes.";
    return verb === "revise" &&
      object(answer).plan_revision === record.plan_revision
      ? "The plan did not change."
      : config.done;
  });
  const onRead = useCallback(() => setRead(true), []);
  const codeField = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (write.codeProblem) codeField.current?.focus();
  }, [write.codeProblem]);
  const label = config.field ? LABELS[config.field] : "";
  // The server says when approving asks for a fresh two-step code (decision 0147).
  const needsCode = verb === "approve" && record.needs_code === true;
  function submit() {
    const path = recordPath(endpoint, text(record.id), verb);
    // the server plans again with what was asked for: nobody types it in the app
    if (verb === "revise") return void write.send(path, {}, true);
    if (!config.field)
      return void write.send(path, {
        plan_revision: Number(record.plan_revision),
        ...(needsCode ? { code: code.trim() } : {}),
      });
    const written = value.trim();
    if (!written && !config.optional)
      return setMissing(`Write the ${label.toLowerCase()}.`);
    return void write.send(path, written ? { [config.field]: written } : {});
  }
  const id = `operation-${verb}`;
  return (
    <DialogShell
      swipeable={false}
      dismissable={!write.pending}
      // the server's text is read in lines, and the top stays while it arrives
      wide={toRead}
      close={close}
      description={
        (config.field && !config.optional) || needsCode
          ? "Fields marked * are required."
          : undefined
      }
    >
      <DialogHeader
        title={config.title}
        close={close}
        disabled={write.pending}
      />
      <WindowForm submit={submit}>
        <DialogBody>
          <FieldGroup>
            {Array.isArray(record.targets) && (
              <Targets record={record} verb={verb} />
            )}
            {config.field && (
              <FieldRow label={label} htmlFor={id} required={!config.optional}>
                <textarea
                  id={id}
                  autoFocus
                  rows={3}
                  value={value}
                  aria-invalid={Boolean(missing) || undefined}
                  aria-describedby={missing ? `${id}-help` : undefined}
                  onChange={(event) => {
                    setValue(event.target.value);
                    setMissing("");
                  }}
                />
                {missing && (
                  <FieldHelp id={`${id}-help`} tone="error">
                    {missing}
                  </FieldHelp>
                )}
              </FieldRow>
            )}
            {needsCode && (
              <FieldRow label="Two-step code" htmlFor={`${id}-code`} required>
                <input
                  id={`${id}-code`}
                  ref={codeField}
                  className={styles.codeInput}
                  autoFocus
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={code}
                  aria-invalid={Boolean(write.codeProblem) || undefined}
                  aria-describedby={`${id}-code-help`}
                  onChange={(event) => {
                    setCode(event.target.value);
                    write.clearCode();
                  }}
                />
                <FieldHelp
                  id={`${id}-code-help`}
                  tone={write.codeProblem ? "error" : "hint"}
                >
                  {write.codeProblem ||
                    "Approving this always asks for a fresh code."}
                </FieldHelp>
              </FieldRow>
            )}
          </FieldGroup>
          {toRead && (
            <ServerSaid
              operation={text(record.id)}
              server={text(object((record.targets as unknown[])?.[0]).name)}
              onRead={onRead}
            />
          )}
          {config.says && <p>{config.says}</p>}
          {write.problem && (
            <p role="alert" className={styles.notice}>
              {write.problem}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <Button
            kind={config.danger ? "danger" : "primary"}
            loading={write.pending}
            isDisabled={toRead && !read}
            autoFocus={!config.field && !needsCode}
            type="submit"
          >
            {config.button}
          </Button>
          <Button onPress={close} isDisabled={write.pending}>
            {verb === "cancel" ? "Keep operation" : "Cancel"}
          </Button>
        </DialogFooter>
      </WindowForm>
    </DialogShell>
  );
}

export function ReconcileDialog({
  resource,
  name,
  close,
}: {
  resource: string;
  name: string;
  close: () => void;
}) {
  const [note, setNote] = useState("");
  const [missing, setMissing] = useState("");
  const write = useSend(close, "Lease reconciled.");
  return (
    <DialogShell
      swipeable={false}
      dismissable={!write.pending}
      close={close}
      description="Fields marked * are required."
    >
      <DialogHeader
        title="Reconcile lease"
        close={close}
        disabled={write.pending}
      />
      <WindowForm
        submit={() =>
          note.trim()
            ? void write.send("/api/v1/leases/reconcile", {
                resource,
                note: note.trim(),
              })
            : setMissing("Write the note.")
        }
      >
        <DialogBody>
          <FieldGroup>
            <FieldRow label="Resource" field={false}>
              <span>{name}</span>
            </FieldRow>
            <FieldRow label="Note" htmlFor="reconcile-note" required>
              <textarea
                id="reconcile-note"
                autoFocus
                rows={3}
                value={note}
                aria-invalid={Boolean(missing) || undefined}
                onChange={(event) => {
                  setNote(event.target.value);
                  setMissing("");
                }}
              />
              {missing && <FieldHelp tone="error">{missing}</FieldHelp>}
            </FieldRow>
          </FieldGroup>
          {write.problem && (
            <p role="alert" className={styles.notice}>
              {write.problem}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <Button kind="primary" loading={write.pending} type="submit">
            Reconcile lease
          </Button>
          <Button onPress={close} isDisabled={write.pending}>
            Cancel
          </Button>
        </DialogFooter>
      </WindowForm>
    </DialogShell>
  );
}
