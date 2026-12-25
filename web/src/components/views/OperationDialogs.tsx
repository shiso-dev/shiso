import { useRef, useState } from "react";
import { Button } from "../ui/Button";
import { FieldHelp } from "../ui/FieldHelp";
import { WriteError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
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
import { modelRoute, recordPath } from "../../api/model-path";
import styles from "./Views.module.css";

/** Per verb: the title, the button, the one text the server needs, and the toast. */
const VERBS: Record<
  string,
  {
    title: string;
    button: string;
    field?: "reason" | "note" | "arguments";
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
    field: "arguments",
    done: "Sent for approval again.",
  },
  cancel: {
    title: "Cancel operation",
    button: "Cancel operation",
    field: "reason",
    done: "Operation cancelled.",
    danger: true,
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
const LABELS = { reason: "Reason", note: "Note", arguments: "Arguments" };

/** Runs one write behind a dialog; a refusal stays in the dialog, in the server's words. */
function useSend(done: () => void, success: string) {
  const { data, queryClient } = useServices();
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState("");
  const [codeProblem, setCodeProblem] = useState("");
  async function send(path: string, body: unknown) {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setProblem("");
    setCodeProblem("");
    try {
      await data.write(path, "POST", body);
      notify(success);
      await queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "views",
      });
      done();
    } catch (failure) {
      if (
        reportError(failure, { fields: true }) === "fields" &&
        failure instanceof WriteError
      ) {
        const { fields: byField, alert } = formErrors(
          failure.detail,
          new Set(["reason", "note", "arguments", "resource", "code"]),
        );
        const { code, ...others } = byField;
        setCodeProblem((code ?? []).join(" "));
        setProblem([...alert, ...Object.values(others).flat()].join(" "));
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  }
  return { pending, problem, codeProblem, send };
}

/** Approving says what is approved and, in the server's words, whom else it affects. */
function Targets({ record, what }: { record: RecordData; what: boolean }) {
  const targets = Array.isArray(record.targets) ? record.targets : [];
  const others = Array.isArray(record.also_affects) ? record.also_affects : [];
  return (
    <FieldGroup>
      {what && text(record.title) && (
        <FieldRow label="Operation" field={false}>
          <span>{text(record.title)}</span>
        </FieldRow>
      )}
      <FieldRow label="Applies to" field={false}>
        {targets.map((item, index) => {
          const target = object(item);
          return (
            <span key={index}>
              {index > 0 && ", "}
              {target.production === true && <ProductionSign />}
              <span>{text(target.name) || "Target"}</span>
            </span>
          );
        })}
      </FieldRow>
      {what && others.length > 0 && (
        <FieldRow label="Also affects" field={false}>
          <ul className={styles.affects}>
            {others.map((other, index) => (
              <li key={index}>{text(other)}</li>
            ))}
          </ul>
        </FieldRow>
      )}
    </FieldGroup>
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
  const plan = object(object(record.latest_plan).content).arguments;
  const [value, setValue] = useState(
    config.field === "arguments" ? JSON.stringify(plan ?? {}, null, 2) : "",
  );
  const [missing, setMissing] = useState("");
  const [code, setCode] = useState("");
  const write = useSend(close, config.done);
  const label = config.field ? LABELS[config.field] : "";
  // The server says when approving asks for a fresh two-step code (decision 0147).
  const needsCode = verb === "approve" && record.needs_code === true;
  function submit() {
    const path = recordPath(endpoint, text(record.id), verb);
    if (!config.field)
      return void write.send(path, {
        plan_revision: Number(record.plan_revision),
        ...(needsCode ? { code: code.trim() } : {}),
      });
    if (config.field === "arguments") {
      let parsed: unknown;
      try {
        parsed = JSON.parse(value);
      } catch {
        parsed = null;
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
        return setMissing("Write the arguments as a JSON object.");
      return void write.send(path, { arguments: parsed });
    }
    if (!value.trim()) return setMissing(`Write the ${label.toLowerCase()}.`);
    return void write.send(path, { [config.field]: value.trim() });
  }
  const id = `operation-${verb}`;
  return (
    <DialogShell
      swipeable={false}
      dismissable={!write.pending}
      close={close}
      description={
        config.field || needsCode ? "Fields marked * are required." : undefined
      }
    >
      <DialogHeader
        title={config.title}
        close={close}
        disabled={write.pending}
      />
      <DialogBody>
        {Array.isArray(record.targets) && (
          <Targets record={record} what={verb === "approve"} />
        )}
        {config.field && (
          <FieldGroup>
            <FieldRow label={label} htmlFor={id} required>
              <textarea
                id={id}
                rows={config.field === "arguments" ? 6 : 3}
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
          </FieldGroup>
        )}
        {needsCode && (
          <FieldGroup>
            <FieldRow label="Two-step code" htmlFor={`${id}-code`} required>
              <input
                id={`${id}-code`}
                autoFocus
                inputMode="numeric"
                autoComplete="one-time-code"
                value={code}
                aria-invalid={Boolean(write.codeProblem) || undefined}
                aria-describedby={`${id}-code-help`}
                onChange={(event) => setCode(event.target.value)}
              />
              <FieldHelp
                id={`${id}-code-help`}
                tone={write.codeProblem ? "error" : "hint"}
              >
                {write.codeProblem ||
                  "Approving this always asks for a fresh code."}
              </FieldHelp>
            </FieldRow>
          </FieldGroup>
        )}
        {write.problem && <p role="alert">{write.problem}</p>}
      </DialogBody>
      <DialogFooter>
        <Button
          kind={config.danger ? "danger" : "primary"}
          loading={write.pending}
          onPress={submit}
        >
          {config.button}
        </Button>
        <Button onPress={close} isDisabled={write.pending}>
          {verb === "cancel" ? "Keep operation" : "Cancel"}
        </Button>
      </DialogFooter>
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
      <DialogBody>
        <FieldGroup>
          <FieldRow label="Resource" field={false}>
            <span>{name}</span>
          </FieldRow>
          <FieldRow label="Note" htmlFor="reconcile-note" required>
            <textarea
              id="reconcile-note"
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
        {write.problem && <p role="alert">{write.problem}</p>}
      </DialogBody>
      <DialogFooter>
        <Button
          kind="primary"
          loading={write.pending}
          onPress={() =>
            note.trim()
              ? void write.send("/api/v1/leases/reconcile", {
                  resource,
                  note: note.trim(),
                })
              : setMissing("Write the note.")
          }
        >
          Reconcile lease
        </Button>
        <Button onPress={close} isDisabled={write.pending}>
          Cancel
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}
