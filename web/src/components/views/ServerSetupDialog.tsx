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
import ServerSaid, { useServerWords } from "./ServerSaid";
import styles from "./Views.module.css";

const OPERATIONS = modelRoute("operations.operation");
const UNDER_WAY = ["queued", "running", "waiting_for_approval"];
const DID_NOT_END = "The set-up did not finish.";
const NOT_RUN = ["rejected", "cancelled"];

interface Choices {
  host: number;
  server: string;
  unit: string;
  control: boolean;
  logs: boolean;
  parts: {
    key: string;
    label: string;
    databases: { id: number; name: string }[];
  }[];
  ready: { part: string; database: number; label: string }[];
}

/** One thing to ask the server for. */
interface Choice {
  label: string;
  part: string;
  action: "allow" | "remove";
  database?: number;
}

const choicesOf = (given: Choices): Choice[] => [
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
];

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
    writeJSON<Choices>(
      recordPath(endpoint, record.id, verb),
      "POST",
      startData.csrf_token,
    ),
  );
  const [chosen, setChosen] = useState(0);
  const [asked, setAsked] = useState<Choice | null>(null);
  const [look, setLook] = useState("");
  const [apply, setApply] = useState("");
  const [approving, setApproving] = useState(false);
  const [pending, setPending] = useState(false);
  const given = choices.data;
  const options = given ? choicesOf(given) : [];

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
    const id = await create("core.setup.look", {
      environment: record.id,
      part: choice.part,
      action: choice.action,
      // every order carries both ticks: what the server has now stays
      control: given!.control,
      logs: given!.logs,
      ...(choice.database ? { database: choice.database } : {}),
    });
    setAsked(choice);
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
        {!given ? (
          <RequestState error={choices.error} retry={() => choices.mutate()} />
        ) : !look ? (
          <FieldGroup>
            <FieldRow label="Odoo service" field={false}>
              <span>
                {given.unit} on {given.server}
              </span>
            </FieldRow>
            <FieldRow label="What to do" htmlFor="server-setup-choice">
              {options.length ? (
                <select
                  id="server-setup-choice"
                  value={chosen}
                  onChange={(event) => setChosen(Number(event.target.value))}
                >
                  {options.map((option, index) => (
                    <option key={option.label} value={index}>
                      {option.label}
                    </option>
                  ))}
                </select>
              ) : (
                <span>
                  This environment has no database on this server to set up.
                </span>
              )}
            </FieldRow>
          </FieldGroup>
        ) : apply ? (
          <Ending
            operation={applied.data}
            id={apply}
            reason={approval?.allowed ? undefined : approval?.reason}
          />
        ) : (
          <Look id={look} choice={asked!} given={given} />
        )}
      </DialogBody>
      <DialogFooter>
        {!given ? null : !look ? (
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
  choice: Choice;
  given: Choices;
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
        You ask for: {choice.label}, {given.unit} on {given.server}.
      </p>
      {result === "ready" ? (
        <ServerSaid operation={id} server={given.server} />
      ) : (
        <p role="alert" className={styles.notice}>
          {result === "nothing"
            ? "Nothing to change: the server is set up this way."
            : reason || message}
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
}: {
  id: string;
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
    <p role="alert" className={styles.notice}>
      {NOT_RUN.includes(state)
        ? "The set-up was not run."
        : words.data?.outcome || DID_NOT_END}{" "}
      {words.data?.reason} {link}
    </p>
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
