import { useEffect, useRef, useState } from "react";
import { ApiError, writeJSON } from "../../api/client";
import { modelRoute, recordPath } from "../../api/model-path";
import { createIntent } from "../../lib/intent";
import { useServices } from "../../lib/services";
import { useAskedOnce } from "../../lib/use-asked-once";
import type { RecordData } from "../../lib/view-types";
import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { FieldHelp } from "../ui/FieldHelp";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FieldGroup, FieldRow } from "./FieldInput";
import { object, ProductionSign, text } from "./Fields";
import { CodeRow, useSend, WindowForm } from "./OperationDialogs";
import { RequestState } from "./RequestState";
import { verbWord } from "./service-words";
import styles from "./Views.module.css";

const OPERATIONS = modelRoute("operations.operation");
const REASON_LENGTH = 500; // the server's limit
const ABANDONED = "Closed without a valid code."; // the reason of the cancel
const BLANK = "\u00a0"; // keeps the height of a line until the facts are there

/** What the server says before the operation is made. */
interface Facts {
  request: boolean;
  services: { name: string; server?: string; state?: string }[];
  client?: string;
  /** Whom a service serves, on its own page. */
  environments?: { name: string; production: boolean }[];
  /** That it serves more, without saying whose. */
  also?: string;
  production: boolean;
  code: boolean;
  /** Who can answer, where somebody else has to. */
  answered_by: string;
  consequence: string;
}

interface Made {
  id: string;
  plan_revision: number;
}

/** What the operation acts on: the environment, or one service on its server. */
function aim(service: boolean, record: RecordData) {
  if (!service)
    return { targets: [{ type: "environment", id: record.id }], arguments: {} };
  return {
    targets: [{ type: "host", id: record.host }],
    arguments:
      record.flavor === "systemd"
        ? { unit: object(record.attributes).unit }
        : { container: object(record.status).container },
  };
}

/** Restart, start or stop: what will happen, asked once. */
export default function ServiceDialog({
  model,
  endpoint,
  verb,
  record,
  close,
}: {
  model: string;
  endpoint: string;
  /** `restart`, or `request_restart` for who has to ask. */
  verb: string;
  record: RecordData;
  close: () => void;
}) {
  const { data, startData } = useServices();
  const word = verbWord(verb);
  const request = verb.startsWith("request_");
  const stop = word === "Stop";
  const title = request ? `Request ${word.toLowerCase()}` : `${word} Odoo`;
  const service = model === "discovery.Resource";
  const asking = useAskedOnce(() =>
    writeJSON<Facts>(
      recordPath(endpoint, record.id, verb),
      "POST",
      startData.csrf_token,
    ),
  );
  const facts = asking.data;
  const waits = Boolean(facts && (facts.request || facts.answered_by));
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  // kept after a wrong code: the next try approves this same operation
  const made = useRef<Made | null>(null);
  const intent = useRef(createIntent());
  const write = useSend(close, () => (waits ? "" : `${word} queued.`));
  const body = useRef<HTMLDivElement>(null);
  const codeField = useRef<HTMLInputElement>(null);
  // In the only field, else on the button; a stop without a field starts on Cancel.
  useEffect(() => {
    const form = body.current?.closest("form");
    if (!facts || !form) return;
    const button = stop ? '[data-kind="secondary"]' : '[type="submit"]';
    (
      form.querySelector<HTMLElement>("textarea, input") ??
      form.querySelector<HTMLElement>(button)
    )?.focus();
  }, [facts, stop]);
  useEffect(() => {
    if (write.codeProblem) codeField.current?.focus();
  }, [write.codeProblem]);

  async function send() {
    if (!facts) return;
    if (!made.current) {
      const operation = {
        action_type: `core.service.${word.toLowerCase()}`,
        action_version: 1,
        ...aim(service, record),
        as_request: facts.request,
        ...(facts.request && reason.trim() ? { reason: reason.trim() } : {}),
      };
      made.current = await writeJSON<Made>(
        OPERATIONS,
        "POST",
        startData.csrf_token,
        operation,
        intent.current.keyFor(operation),
      );
    }
    if (facts.code)
      await data.write(
        recordPath(OPERATIONS, made.current.id, "approve"),
        "POST",
        { plan_revision: made.current.plan_revision, code: code.trim() },
      );
  }
  /** Closing after a wrong code cancels the operation this window made. */
  async function cancel(id: string) {
    try {
      await writeJSON(
        recordPath(OPERATIONS, id, "cancel"),
        "POST",
        startData.csrf_token,
        { reason: ABANDONED },
      );
    } catch (error) {
      // 409: it moved on meanwhile, and the server says how
      notify(
        error instanceof ApiError && error.status === 409
          ? error.message
          : `The ${word.toLowerCase()} still waits for approval. Cancel it on its page.`,
        "error",
      );
    }
    void write.reread();
  }
  // open until the cancel is answered: a closed window leaves nothing waiting
  const [leaving, setLeaving] = useState(false);
  async function leave() {
    setLeaving(true);
    if (made.current) await cancel(made.current.id);
    close();
  }
  const busy = write.pending || leaving;
  return (
    <DialogShell
      swipeable={false}
      dismissable={!busy}
      close={() => void leave()}
      description={facts?.code ? "Fields marked * are required." : undefined}
    >
      <DialogHeader title={title} close={() => void leave()} disabled={busy} />
      <WindowForm submit={() => void write.run(send, true)}>
        <DialogBody>
          <div ref={body}>
            <FieldGroup>
              {facts?.client && (
                <FieldRow label="Client" field={false}>
                  <span>{facts.client}</span>
                </FieldRow>
              )}
              {!service && (
                <FieldRow label="Environment" field={false}>
                  <span>
                    {facts?.production && <ProductionSign />}
                    {text(record.name)}
                  </span>
                </FieldRow>
              )}
              {service && Boolean(facts?.environments?.length) && (
                <FieldRow label="Environment" field={false}>
                  <span>
                    {facts!.environments!.map((one) => (
                      <span key={one.name} className={styles.serviceName}>
                        {one.production && <ProductionSign />}
                        {one.name}
                      </span>
                    ))}
                  </span>
                </FieldRow>
              )}
              <FieldRow label="Service" field={false}>
                <span>
                  {facts
                    ? facts.services.map((one) => (
                        <span
                          key={`${one.name} ${one.server}`}
                          className={styles.serviceName}
                        >
                          {one.name}
                          {one.server && <small> on {one.server}</small>}
                          {one.state && <small>: {one.state}</small>}
                        </span>
                      ))
                    : BLANK}
                </span>
              </FieldRow>
              {request && (
                <FieldRow label="Reason" htmlFor="service-reason">
                  <textarea
                    id="service-reason"
                    rows={3}
                    maxLength={REASON_LENGTH}
                    value={reason}
                    aria-describedby="service-answered-by"
                    onChange={(event) => setReason(event.target.value)}
                  />
                  <FieldHelp id="service-answered-by">
                    The approver reads this.
                  </FieldHelp>
                </FieldRow>
              )}
              {facts?.code && (
                <CodeRow
                  id="service-code"
                  input={codeField}
                  value={code}
                  problem={write.codeProblem}
                  change={(typed) => {
                    setCode(typed);
                    write.clearCode();
                  }}
                />
              )}
            </FieldGroup>
            {/* production may ask for a code or name who answers: its place is kept */}
            {!facts && !request && record.kind === "production" && (
              <div className={styles.serviceReserved} />
            )}
            {facts?.also && <p>{facts.also}</p>}
            <p>{facts?.consequence ?? BLANK}</p>
            {!facts?.code && facts?.answered_by && <p>{facts.answered_by}</p>}
            <RequestState error={asking.error} retry={() => asking.mutate()} />
            {write.problem && (
              <p role="alert" className={styles.notice}>
                {write.problem}
              </p>
            )}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button
            kind={stop && !request ? "danger" : "primary"}
            loading={write.pending}
            isDisabled={!facts || leaving}
            type="submit"
          >
            {request ? title : word}
          </Button>
          <Button onPress={() => void leave()} isDisabled={busy}>
            Cancel
          </Button>
        </DialogFooter>
      </WindowForm>
    </DialogShell>
  );
}
