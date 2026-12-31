import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { writeJSON } from "../../api/client";
import { modelRoute, recordPath } from "../../api/model-path";
import { refetching } from "../../lib/background";
import { dialogInfo, reportError, routeError } from "../../lib/error-routing";
import { waitPoll } from "../../lib/limits";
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
import {
  Refused,
  SaidBox,
  useServerWords,
  type ServerWords,
} from "./ServerSaid";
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
    /** "Backups of", before the database. */
    ready_label: string;
    databases: { id: number; name: string }[];
  }[];
  ready: { part: string; database: number; name: string; label: string }[];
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

const CONTROL_HELP = "SHISO may start, stop and restart this Odoo service.";
const LOGS_HELP = "The log can hold names and email addresses of customers";
const ONLY_LOOKS =
  "Check only looks: you read what would change and approve it before anything is done.";
const FOR_BACKUPS =
  "Prepares the server, so that SHISO can make these backups.";

/** One thing to ask the server for. */
interface Choice {
  label: string;
  part: string;
  action: "allow" | "remove";
  database?: number;
  /** The database's name, where the choice is about one. */
  name?: string;
}

/** What was asked, as it was asked: the steps after the first show this. */
type Asked = Choice &
  Ticks &
  Pick<Service, "host" | "server" | "unit"> & {
    service: number;
    last: boolean; // the last thing that is set up is taken away
    goes: boolean; // and with it a right that was given
  };

/** A check that was closed while the server looked, to go on with. */
interface Kept {
  look: string;
  asked: Asked;
}

/** What is ready is left out, unless the set-up is outdated and has to be made again. What takes
 * something away stands last: it is never what a window starts on beside something else. */
const choicesOf = (given: Service, outdated: boolean): Choice[] => [
  ...given.parts.flatMap((part) =>
    part.databases
      .filter(
        (database) =>
          outdated ||
          !given.ready.some(
            (one) => one.part === part.key && one.database === database.id,
          ),
      )
      .map((database) => ({
        label: `${part.ready_label} ${database.name}`,
        part: part.key,
        action: "allow" as const,
        database: database.id,
        name: database.name,
      })),
  ),
  // the two ticks alone, where there is a set-up that they stand beside
  ...(given.ready.length
    ? [
        {
          label: "Change what SHISO may do",
          part: "service",
          action: "allow" as const,
        },
      ]
    : []),
  ...given.ready.map((one) => ({
    label: `Take away: ${one.label}`,
    part: one.part,
    action: "remove" as const,
    ...(one.database ? { database: one.database, name: one.name } : {}),
  })),
];

/** What taking a backup away ends, and what stays: `can` is "can then no longer" before the check
 * and "can no longer" after it. */
const backupsGo = (choice: Choice | undefined, can: string) =>
  choice?.part === "backup" && choice.action === "remove"
    ? `SHISO ${can} back up ${choice.name}. The backups stay on the server.`
    : "";

/** All that a choice ends, one sentence after the other: the backups, and with the last thing that
 * is set up the rights too. */
function Lost({
  choice,
  goes,
  done,
}: {
  choice: Choice | undefined;
  goes: boolean;
  done?: boolean;
}) {
  const can = done ? "can no longer" : "can then no longer";
  return (
    <>
      {backupsGo(choice, can) && <p>{backupsGo(choice, can)}</p>}
      {goes && (
        <p>
          SHISO {done ? "can" : "may then"} no longer start, stop or read the
          log of this service.
        </p>
      )}
    </>
  );
}

/** The ticks a choice starts from. What is taken away last takes them along: afterwards this page
 * offers no way to change them. */
const ticksFor = (given: Service, choice: Choice): Ticks =>
  choice.action === "remove" && given.ready.length === 1
    ? { control: false, logs: false }
    : { control: given.control, logs: given.logs };

interface Operation extends RecordData {
  state: string;
}

/** An operation of this window, read again while it is under way. */
function useOperation(id: string) {
  const { data, queryClient } = useServices();
  // the minute of asking often starts again with every state: after an approval the server works
  const since = useRef({ state: "", at: 0 });
  const found = useQuery({
    queryKey: ["server-setup-operation", id],
    queryFn: (context) =>
      data.read(
        recordPath(OPERATIONS, id),
        refetching(context),
      ) as Promise<Operation>,
    enabled: Boolean(id),
    refetchInterval: (query) => {
      const state = query.state.data?.state ?? "";
      if (!UNDER_WAY.includes(state)) {
        since.current = { state: "", at: 0 }; // the next one starts its own minute
        return false;
      }
      if (since.current.state !== state)
        since.current = { state, at: Date.now() };
      return waitPoll(since.current.at);
    },
  });
  // what it changed is on the page behind the window
  const ended = found.data && !UNDER_WAY.includes(found.data.state);
  useEffect(() => {
    if (!ended) return;
    void queryClient.invalidateQueries({ queryKey: ["record"] });
    void queryClient.invalidateQueries({ queryKey: ["chatter"] });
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
  const { data, queryClient, startData } = useServices();
  const choices = useAskedOnce(() =>
    writeJSON<{
      services: Service[];
      gone?: Gone[];
      outdated?: boolean;
      waiting?: string | null;
    }>(recordPath(endpoint, record.id, verb), "POST", startData.csrf_token),
  );
  const keptKey = ["server-setup-look", record.id];
  const [kept] = useState(() => queryClient.getQueryData<Kept>(keptKey));
  // the service, where there are several
  const [picked, setPicked] = useState(kept?.asked.service ?? 0);
  const [chosen, setChosen] = useState(0);
  const [asked, setAsked] = useState<Asked | null>(kept?.asked ?? null);
  const [ticked, setTicked] = useState<Ticks | null>(null);
  const [look, setLook] = useState(kept?.look ?? "");
  const [apply, setApply] = useState("");
  const [refusal, setRefusal] = useState("");
  const [approving, setApproving] = useState(false);
  const [pending, setPending] = useState(false);
  const services = choices.data?.services;
  const several = (services?.length ?? 0) > 1;
  const given = several
    ? services!.find((one) => one.id === picked)
    : services?.[0];
  const outdated = choices.data?.outdated ?? false;
  const options = given && !given.reason ? choicesOf(given, outdated) : [];
  const unavailable = given?.parts.filter((part) => part.reason) ?? [];
  const ticks =
    ticked ?? (options.length ? ticksFor(given!, options[chosen]) : null);
  const last =
    options[chosen]?.action === "remove" && given!.ready.length === 1;
  // the last thing takes the rights along, where one was given
  const goes = last && (given!.control || given!.logs);

  const looked = useOperation(look);
  const lookState = looked.data?.state ?? "queued";
  const words = useServerWords(look, lookState);
  const looking = UNDER_WAY.includes(lookState);
  const answer = looking ? undefined : words.data;
  const applied = useOperation(apply);
  const approval = applied.data?.actions?.approve;

  async function create(
    kind: string,
    host: number,
    args: object,
    refused: (failure: unknown) => void = reportError,
  ) {
    setPending(true);
    try {
      const made = (await data.write(OPERATIONS, "POST", {
        action_type: kind,
        action_version: 1,
        targets: [{ type: "host", id: host }],
        arguments: args,
      })) as { id: string };
      return made.id;
    } catch (failure) {
      refused(failure);
      return "";
    } finally {
      setPending(false);
    }
  }
  async function check() {
    setRefusal("");
    const choice = options[chosen];
    const { control, logs } = ticks!;
    // the two ticks alone: with neither of them it takes them away
    const action =
      choice.part !== "service" || control || logs ? choice.action : "remove";
    const id = await create("core.setup.look", given!.host, {
      environment: record.id,
      service: given!.id,
      part: choice.part,
      action,
      // every order carries both ticks, as they are to be afterwards
      control,
      logs,
      ...(choice.database ? { database: choice.database } : {}),
    });
    if (!id) return;
    const { host, server, unit, id: service } = given!;
    const ticked = { control, logs, host, server, unit, service };
    const now = { ...choice, action, ...ticked, last, goes };
    setAsked(now);
    setLook(id);
    queryClient.setQueryData<Kept>(keptKey, { look: id, asked: now });
  }
  const forget = () => queryClient.removeQueries({ queryKey: keptKey });
  const again = () => {
    forget();
    setLook("");
    setApply("");
  };
  // somebody else may have checked since: the server's sentence, and back to the choice
  const refused = (failure: unknown) => {
    const route = routeError(failure, { fields: true });
    if (route !== "message" && route !== "fields") return reportError(failure);
    setRefusal(dialogInfo(failure, "message").message);
    again();
  };
  async function setUp() {
    const id = await create("core.setup.apply", asked!.host, { look }, refused);
    if (!id) return;
    forget();
    setApply(id);
    setApproving(true);
  }
  // only a check that is still under way is gone on with
  const leave = () => {
    if (!looking) forget();
    close();
  };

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

  const failed = looked.error ?? words.error;
  const nothing = !apply && answer?.result === "nothing";
  return (
    <DialogShell close={leave} wide>
      <DialogHeader title="Server setup" close={leave} />
      <DialogBody>
        {!services ? (
          <RequestState error={choices.error} retry={() => choices.mutate()} />
        ) : !look ? (
          <>
            {refusal && (
              <p role="alert" className={styles.notice}>
                {refusal}
              </p>
            )}
            {choices.data!.waiting && (
              <p className={styles.notice}>
                A set-up waits for approval.{" "}
                <RecordLink
                  to={`/operations/${choices.data!.waiting}`}
                  label="Open it"
                />
              </p>
            )}
            {options.length > 0 && (
              <p>
                {options[chosen].part === "backup" &&
                  options[chosen].action === "allow" &&
                  `${FOR_BACKUPS} `}
                {ONLY_LOOKS}
              </p>
            )}
            <FieldGroup fixed>
              <FieldRow
                label="Odoo service"
                htmlFor={several ? "server-setup-service" : undefined}
                required={several}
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
                    <option value="" disabled>
                      Choose the Odoo service
                    </option>
                    {services.map((one) => (
                      <option key={one.id} value={one.id}>
                        {one.unit} on {one.server}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span>{given!.unit}</span>
                )}
              </FieldRow>
              {given && (
                <FieldRow label="Server" field={false}>
                  <span>{given.server}</span>
                </FieldRow>
              )}
              {given && !given.reason && (
                <FieldRow
                  label="What to do"
                  htmlFor={
                    options.length > 1 || unavailable.length
                      ? "server-setup-choice"
                      : undefined
                  }
                >
                  {options.length > 1 || unavailable.length ? (
                    <>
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
                      <Lost choice={options[chosen]} goes={!!goes} />
                    </>
                  ) : (
                    <span>
                      {options[0]?.label ??
                        (several
                          ? "This Odoo service serves no database of this environment."
                          : "This environment has no database on this server to set up.")}
                    </span>
                  )}
                </FieldRow>
              )}
              {ticks && !last && <TickRows ticks={ticks} change={setTicked} />}
            </FieldGroup>
            {given?.reason && (
              <p role="alert" className={styles.notice}>
                {given.reason}
              </p>
            )}
            {choices.data!.gone?.map((one) => (
              <p key={one.command} className={styles.notice}>
                {one.label}: the Odoo service it was set up for is gone. To take
                it away, type on {one.server}: <code>{one.command}</code>
              </p>
            ))}
          </>
        ) : apply ? (
          <Ending
            asked={asked!}
            operation={applied.data}
            id={apply}
            reason={approval?.allowed ? undefined : approval?.reason}
          />
        ) : (
          <>
            {/* in the place of the first step's sentence, so that the rows do not move */}
            <p role="status">
              {answer?.result
                ? "The server has looked. Nothing has changed."
                : answer || failed
                  ? "Nothing has changed."
                  : "The server is looking. Nothing changes."}
            </p>
            <AskedRows asked={asked!} />
            {failed ? (
              <RequestState
                error={failed}
                retry={() =>
                  void Promise.all([looked.refetch(), words.refetch()])
                }
              />
            ) : (
              <Look asked={asked!} answer={answer} />
            )}
          </>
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
        ) : apply ? (
          <Working
            state={applied.data?.state ?? "queued"}
            button={buttonOf(asked!)}
            again={again}
          />
        ) : nothing || failed ? null : !answer ? (
          <Button kind="primary" loading>
            Check
          </Button>
        ) : answer.result === "ready" ? (
          <Button kind="primary" loading={pending} onPress={() => void setUp()}>
            {buttonOf(asked!)}
          </Button>
        ) : (
          <Button kind="primary" onPress={again}>
            Check again
          </Button>
        )}
        <Button kind={nothing ? "primary" : "secondary"} onPress={leave}>
          Close
        </Button>
      </DialogFooter>
    </DialogShell>
  );
}

const buttonOf = (asked: Asked) =>
  asked.action === "remove" ? "Take away" : "Set up";

/** The two rights: ticked in the first step, only shown afterwards. */
function TickRows({
  ticks,
  change,
}: {
  ticks: Ticks;
  change?: (ticks: Ticks) => void;
}) {
  return (
    [
      ["control", "Start and stop", CONTROL_HELP],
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
        disabled={!change}
        onChange={(event) =>
          change?.({ ...ticks, [key]: event.target.checked })
        }
      />
    </FieldRow>
  ));
}

function AskedRows({ asked }: { asked: Asked }) {
  return (
    <FieldGroup fixed>
      <FieldRow label="Odoo service" field={false}>
        <span>{asked.unit}</span>
      </FieldRow>
      <FieldRow label="Server" field={false}>
        <span>{asked.server}</span>
      </FieldRow>
      <FieldRow label="What to do" field={false}>
        <span>{asked.label}</span>
        {asked.goes && <Lost choice={asked} goes />}
      </FieldRow>
      {!asked.last && <TickRows ticks={asked} />}
    </FieldGroup>
  );
}

/** What the server said to the check, under what was asked in SHISO's words. */
function Look({
  asked,
  answer,
}: {
  asked: Asked;
  answer: ServerWords | undefined;
}) {
  if (!answer) return null;
  const { result, reason, message, lines, service } = answer;
  // the text and the button that acts on it come from one answer, so they arrive together
  const said = result === "ready" ? lines.join("\n") : reason;
  const box = said && (
    <SaidBox server={asked.server} service={service}>
      {said}
    </SaidBox>
  );
  if (result === "refused")
    return (
      <>
        <Refused />
        {box}
      </>
    );
  if (box) return box;
  return result === "nothing" ? (
    <p role="status">
      Nothing to change:{" "}
      {backupsGo(asked, "can no longer")
        ? `this is no longer set up on the server. ${backupsGo(asked, "can no longer")}`
        : "the server is set up this way."}
    </p>
  ) : (
    <p role="alert" className={styles.notice}>
      {message}
    </p>
  );
}

const WORKING: Record<string, string> = {
  remove: "The server is taking it away.",
  service: "The server is making the change.",
  allow: "The server is setting it up.",
};

/** From the approval to the end. */
function Ending({
  id,
  operation,
  reason,
  asked,
}: {
  id: string;
  asked: Asked;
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
  if (UNDER_WAY.includes(state)) {
    const doing =
      asked.action === "remove"
        ? "remove"
        : asked.part === "service"
          ? "service"
          : "allow";
    return <p role="status">{WORKING[doing]}</p>;
  }
  if (state === "succeeded")
    return (
      <>
        <p role="status">Done.</p>
        <Lost choice={asked} goes={asked.goes} done />
        {asked.part === "backup" && asked.action === "allow" && (
          <p>
            SHISO can now back up{" "}
            <RecordLink
              to={`/hosts/${asked.host}?view=workspace&child=${asked.database}`}
              label={asked.name!}
            />
            . The set-up itself made no backup.
          </p>
        )}
      </>
    );
  return (
    <>
      <p role="alert" className={styles.notice}>
        {NOT_RUN.includes(state)
          ? "The set-up was not run."
          : words.data?.outcome || DID_NOT_END}
      </p>
      {words.data?.reason && (
        <SaidBox server={asked.server} service={words.data.service}>
          {words.data.reason}
        </SaidBox>
      )}
      <p>{link}</p>
    </>
  );
}

/** The footer after the approval: the button keeps its place while the server works. */
function Working({
  state,
  button,
  again,
}: {
  state: string;
  button: string;
  again: () => void;
}) {
  if (state === "succeeded" || state === "waiting_for_approval") return null;
  return UNDER_WAY.includes(state) ? (
    <Button kind="primary" loading>
      {button}
    </Button>
  ) : (
    <Button kind="primary" onPress={again}>
      Check again
    </Button>
  );
}
