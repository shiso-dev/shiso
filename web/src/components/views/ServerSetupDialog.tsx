import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { writeJSON } from "../../api/client";
import { modelRoute, recordPath } from "../../api/model-path";
import { refetching } from "../../lib/background";
import { reportError } from "../../lib/error-routing";
import { POLL_OPERATION_MS } from "../../lib/limits";
import { useServices } from "../../lib/services";
import type { RecordData } from "../../lib/view-types";
import { useAskedOnce } from "../../lib/use-asked-once";
import { Button } from "../ui/Button";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FieldGroup, FieldRow } from "./FieldInput";
import OperationDialog from "./OperationDialogs";
import { RecordLink } from "./RecordLink";
import { RequestState } from "./RequestState";
import ServerSaid, { SaidBox, useServerWords } from "./ServerSaid";
import styles from "./Views.module.css";

const OPERATIONS = modelRoute("operations.operation");
const UNDER_WAY = ["queued", "running", "waiting_for_approval"];
const DID_NOT_END = "The set-up did not finish.";
const NOT_RUN = ["rejected", "cancelled"];

/** One Odoo service of the environment, and what can be asked of its server. */
interface Service {
  id: number;
  host: number;
  server: string;
  unit: string;
  /** Why nothing can be set up for it; empty when something can. */
  reason: string;
  control: boolean;
  logs: boolean;
  parts: {
    key: string;
    label: string;
    reason: string;
    databases: { id: number; name: string }[];
  }[];
  ready: { part: string; database: number; label: string }[];
}

/** What was set up for a service that is no more. */
interface Gone {
  label: string;
  server: string;
  command: string;
}

interface Ticks {
  control: boolean;
  logs: boolean;
}

const LOGS_HELP = "The log can hold names and email addresses of customers";

/** One thing to ask the server for. */
interface Choice {
  label: string;
  part: string;
  action: "allow" | "remove";
  database?: number;
}

const choicesOf = (given: Service): Choice[] => [
  ...given.parts.flatMap((part) =>
    part.databases.map((database) => ({
      label: `${part.label}: ${database.name}`,
      part: part.key,
      action: "allow" as const,
      database: database.id,
    })),
  ),
  ...given.ready.map((one) => ({
    label: `Take away: ${one.label}`,
    part: one.part,
    action: "remove" as const,
    ...(one.database ? { database: one.database } : {}),
  })),
  // the two ticks alone, where there is a set-up that they stand beside
  ...(given.ready.length
    ? [
        {
          label: "Change the ticks",
          part: "service",
          action: "allow" as const,
        },
      ]
    : []),
];

/** The ticks a choice starts from. What is taken away last takes them along: afterwards this page
 * offers no way to change them. */
const ticksFor = (given: Service, choice: Choice): Ticks =>
  choice.action === "remove" && given.ready.length === 1
    ? { control: false, logs: false }
    : { control: given.control, logs: given.logs };

const said = (allowed: boolean) => (allowed ? "allowed" : "not allowed");

interface Operation extends RecordData {
  state: string;
}

/** An operation of this window, read again while it is under way. */
function useOperation(id: string) {
  const { data, queryClient } = useServices();
  const found = useQuery({
    queryKey: ["server-setup-operation", id],
    queryFn: (context) =>
      data.read(
        recordPath(OPERATIONS, id),
        refetching(context),
      ) as Promise<Operation>,
    enabled: Boolean(id),
    refetchInterval: (query) =>
      UNDER_WAY.includes(query.state.data?.state ?? "")
        ? POLL_OPERATION_MS
        : false,
  });
  // what it changed is on the page behind the window
  const ended = found.data && !UNDER_WAY.includes(found.data.state);
  useEffect(() => {
    if (ended) void queryClient.invalidateQueries({ queryKey: ["record"] });
  }, [ended, queryClient]);
  return found;
}

/** Setting up the server of an environment: choose, check, read, set up, done. The server looks and
 * the person reads what it would do before anything is approved. */
export default function ServerSetupDialog({
  endpoint,
  verb,
  record,
  close,
}: {
  endpoint: string;
  verb: string;
  record: RecordData;
  close: () => void;
}) {
  const { data, startData } = useServices();
  const choices = useAskedOnce(() =>
    writeJSON<{ services: Service[]; gone?: Gone[] }>(
      recordPath(endpoint, record.id, verb),
      "POST",
      startData.csrf_token,
    ),
  );
  const [picked, setPicked] = useState(0); // the service, where there are several
  const [chosen, setChosen] = useState(0);
  const [asked, setAsked] = useState<(Choice & Ticks) | null>(null);
  const [ticked, setTicked] = useState<Ticks | null>(null);
  const [look, setLook] = useState("");
  const [apply, setApply] = useState("");
  const [approving, setApproving] = useState(false);
  const [pending, setPending] = useState(false);
  const services = choices.data?.services;
  const several = (services?.length ?? 0) > 1;
  const given = several
    ? services!.find((one) => one.id === picked)
    : services?.[0];
  const options = given && !given.reason ? choicesOf(given) : [];
  const unavailable = given?.parts.filter((part) => part.reason) ?? [];
  const ticks =
    ticked ?? (options.length ? ticksFor(given!, options[chosen]) : null);

  async function create(kind: string, args: object) {
    setPending(true);
    try {
      const made = (await data.write(OPERATIONS, "POST", {
        action_type: kind,
        action_version: 1,
        targets: [{ type: "host", id: given!.host }],
        arguments: args,
      })) as { id: string };
      return made.id;
    } catch (failure) {
      reportError(failure);
      return "";
    } finally {
      setPending(false);
    }
  }
  async function check() {
    const choice = options[chosen];
    const { control, logs } = ticks!;
    // the two ticks alone: with neither of them it takes them away
    const action =
      choice.part !== "service" || control || logs ? choice.action : "remove";
    const id = await create("core.setup.look", {
      environment: record.id,
      service: given!.id,
      part: choice.part,
      action,
      // every order carries both ticks, as they are to be afterwards
      control,
      logs,
      ...(choice.database ? { database: choice.database } : {}),
    });
    setAsked({ ...choice, control, logs });
    setLook(id);
  }
  async function setUp() {
    setApply(await create("core.setup.apply", { look }));
    setApproving(true);
  }
  const again = () => {
    setLook("");
    setApply("");
  };

  const applied = useOperation(apply);
  const approval = applied.data?.actions?.approve;
  if (
    approving &&
    applied.data?.state === "waiting_for_approval" &&
    approval?.allowed
  )
    return (
      <OperationDialog
        verb="approve"
        record={applied.data}
        close={() => {
          setApproving(false);
          void applied.refetch().then((found) => {
            // Cancel and Approve both close: the operation says which it was
            if (found.data?.state === "waiting_for_approval") close();
          });
        }}
      />
    );

  return (
    <DialogShell close={close}>
      <DialogHeader title="Server setup" close={close} />
      <DialogBody>
        {!services ? (
          <RequestState error={choices.error} retry={() => choices.mutate()} />
        ) : !look ? (
          <FieldGroup>
            <FieldRow
              label="Odoo service"
              htmlFor={several ? "server-setup-service" : undefined}
              field={several}
            >
              {several ? (
                <select
                  id="server-setup-service"
                  required
                  value={picked || ""}
                  onChange={(event) => {
                    setPicked(Number(event.target.value));
                    setChosen(0);
                    setTicked(null);
                  }}
                >
                  <option value="" disabled />
                  {services.map((one) => (
                    <option key={one.id} value={one.id}>
                      {one.unit} on {one.server}
                    </option>
                  ))}
                </select>
              ) : (
                <span>
                  {given!.unit} on {given!.server}
                </span>
              )}
            </FieldRow>
            {given?.reason && (
              <p role="alert" className={styles.notice}>
                {given.reason}
              </p>
            )}
            {given && !given.reason && (
              <FieldRow label="What to do" htmlFor="server-setup-choice">
                {options.length || unavailable.length ? (
                  <select
                    id="server-setup-choice"
                    value={chosen}
                    onChange={(event) => {
                      setChosen(Number(event.target.value));
                      setTicked(null);
                    }}
                  >
                    {options.map((option, index) => (
                      <option key={option.label} value={index}>
                        {option.label}
                      </option>
                    ))}
                    {unavailable.map((part) => (
                      <option key={part.key} disabled>
                        {part.label}: {part.reason}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span>
                    {several
                      ? "This Odoo service serves no database of this environment."
                      : "This environment has no database on this server to set up."}
                  </span>
                )}
              </FieldRow>
            )}
            {ticks &&
              (
                [
                  ["control", "Start and stop", undefined],
                  ["logs", "Logs", LOGS_HELP],
                ] as const
              ).map(([key, label, help]) => (
                <FieldRow
                  key={key}
                  label={label}
                  htmlFor={`server-setup-${key}`}
                  help={help}
                  field={false}
                >
                  <input
                    id={`server-setup-${key}`}
                    type="checkbox"
                    checked={ticks[key]}
                    onChange={(event) =>
                      setTicked({ ...ticks, [key]: event.target.checked })
                    }
                  />
                </FieldRow>
              ))}
            {choices.data!.gone?.map((one) => (
              <p key={one.command} className={styles.notice}>
                {one.label}: the Odoo service it was set up for is gone. To take
                it away, type on {one.server}: <code>{one.command}</code>
              </p>
            ))}
          </FieldGroup>
        ) : apply ? (
          <Ending
            server={given!.server}
            operation={applied.data}
            id={apply}
            reason={approval?.allowed ? undefined : approval?.reason}
          />
        ) : (
          <Look id={look} choice={asked!} given={given!} />
        )}
      </DialogBody>
      <DialogFooter>
        {!services ? null : !look ? (
          <Button
            kind="primary"
            loading={pending}
            isDisabled={!options.length}
            onPress={() => void check()}
          >
            Check
          </Button>
        ) : (
          <NextStep
            look={look}
            apply={apply}
            state={applied.data?.state}
            pending={pending}
            setUp={() => void setUp()}
            again={again}
          />
        )}
        <Button onPress={close}>Close</Button>
      </DialogFooter>
    </DialogShell>
  );
}

/** What the server said to the check, under what was asked in SHISO's words. */
function Look({
  id,
  choice,
  given,
}: {
  id: string;
  choice: Choice & Ticks;
  given: Service;
}) {
  const operation = useOperation(id);
  const state = operation.data?.state ?? "queued";
  const words = useServerWords(id, state);
  const failed = operation.error ?? words.error;
  if (failed)
    return (
      <RequestState
        error={failed}
        retry={() => void Promise.all([operation.refetch(), words.refetch()])}
      />
    );
  if (UNDER_WAY.includes(state) || !words.data)
    return <p role="status">The server is looking. Nothing changes.</p>;
  const { result, reason, message } = words.data;
  return (
    <>
      <p>
        You ask for: {choice.label}, {given.unit} on {given.server}. Start and
        stop: {said(choice.control)}. Logs: {said(choice.logs)}.
      </p>
      {result === "ready" ? (
        <ServerSaid operation={id} server={given.server} />
      ) : reason ? (
        <SaidBox server={given.server} service={words.data.service}>
          {reason}
        </SaidBox>
      ) : (
        <p role="alert" className={styles.notice}>
          {result === "nothing"
            ? "Nothing to change: the server is set up this way."
            : message}
        </p>
      )}
    </>
  );
}

/** From the approval to the end. */
function Ending({
  id,
  operation,
  reason,
  server,
}: {
  id: string;
  server: string;
  operation: Operation | undefined;
  reason: string | undefined;
}) {
  const state = operation?.state ?? "queued";
  const words = useServerWords(id, state);
  const link = (
    <RecordLink to={`/operations/${id}`} label="Open the operation" />
  );
  if (state === "waiting_for_approval")
    return (
      <p>
        {reason ?? "Waiting for approval."} {link}
      </p>
    );
  if (UNDER_WAY.includes(state))
    return <p role="status">The server is setting it up.</p>;
  if (state === "succeeded") return <p role="status">Done.</p>;
  return (
    <>
      <p role="alert" className={styles.notice}>
        {NOT_RUN.includes(state)
          ? "The set-up was not run."
          : words.data?.outcome || DID_NOT_END}{" "}
        {link}
      </p>
      {words.data?.reason && (
        <SaidBox server={server} service={words.data.service}>
          {words.data.reason}
        </SaidBox>
      )}
    </>
  );
}

function NextStep({
  look,
  apply,
  state,
  pending,
  setUp,
  again,
}: {
  look: string;
  apply: string;
  state: string | undefined;
  pending: boolean;
  setUp: () => void;
  again: () => void;
}) {
  const operation = useOperation(look);
  const words = useServerWords(look, operation.data?.state ?? "queued");
  const looking = UNDER_WAY.includes(operation.data?.state ?? "queued");
  if (apply)
    return state && !UNDER_WAY.includes(state) && state !== "succeeded" ? (
      <Button kind="primary" onPress={again}>
        Check again
      </Button>
    ) : null;
  if (looking || !words.data) return null;
  return words.data.result === "ready" ? (
    <Button kind="primary" loading={pending} onPress={setUp}>
      Set up
    </Button>
  ) : (
    <Button kind="primary" onPress={again}>
      Check again
    </Button>
  );
}
